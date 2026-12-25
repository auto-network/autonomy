"""Workspace config composed from ``autonomy.workspace#1`` Settings.

Replaces the yaml-reading ``project_config`` module. Callers see typed
dataclasses (:class:`WorkspaceV1`, :class:`RepoMount`, :class:`VaultLink`,
:class:`OrgOverride`) composed from Settings the dispatcher / session
launcher / dashboard need; the actual Setting read goes through
``tools.graph.ops.read_set`` / ``get_setting`` so per-org routing stays in
the ops layer.

Composition rules:

* ``autonomy.workspace#1`` → one WorkspaceV1 per Setting. The owning org
  (``graph_project``) is the org-slug of the DB the Setting lives in —
  implicit in the Setting primitive; surfaced by iterating orgs via
  :func:`tools.graph.org_ops.list_orgs`.
* ``vault_links`` on the workspace row → :class:`VaultLink` tuple: secret
  files delivered from the audited vault at launch (auto-2eqpb).
* ``autonomy.org#1`` → :class:`OrgOverride` for the identity cascade in
  ``tools.dashboard.org_identity``.

``autonomy.artifact-path#1`` (this machine's own store) still locates
machine-located MOUNTS (workspace_manager._machine_located_mount_source).

Spec refs: graph://0d3f750f-f9c (Setting primitive), graph://bcce359d-a1d
(cross-org search architecture).
"""

from __future__ import annotations

import logging
import os
import threading
import time
import re as _re
import unicodedata as _unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from agents import organization_trust
from agents.env_sources import CREDENTIAL_ENV_PREFIX
from tools.graph import cross_org, ops, org_ops
from tools.graph.capability_chain import shipped_contracts, shipped_implementations
from tools.graph.schemas.github_credential import entry_here
from tools.graph.schemas.registry import get_schema
from tools.graph.schemas.workspace import (
    LOCAL_REPO_NAME_RE,
    WORKSPACE_SET_ID,
    WORKSPACE_REVISION,
    WORKSPACE_REVISION_2,
)
from tools.graph.schemas.org import ORG_SET_ID, ORG_REVISION
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID
from tools.graph.schemas.mount import (
    SET_ID as MOUNT_SET_ID,
    MOUNT_SCHEMA_REVISION_5 as MOUNT_REVISION_5,
    WorkspaceMountV5,
)
from tools.graph.schemas.workspace_capability_enable import (
    SET_ID as WORKSPACE_CAPABILITY_ENABLE_SET_ID,
    SCHEMA_REVISION as WORKSPACE_CAPABILITY_ENABLE_REVISION,
)
from tools.graph.schemas.org_capability_install import (
    SET_ID as ORG_CAPABILITY_INSTALL_SET_ID,
    SCHEMA_REVISION as ORG_CAPABILITY_INSTALL_REVISION,
)
from tools.graph.schemas.capability_impl import (
    SET_ID as CAPABILITY_IMPL_SET_ID,
    SCHEMA_REVISION as CAPABILITY_IMPL_REVISION,
)
from tools.graph.schemas.capability_contract import (
    SET_ID as CAPABILITY_CONTRACT_SET_ID,
    SCHEMA_REVISION as CAPABILITY_CONTRACT_REVISION,
)
from tools.graph.schemas.org_capability_primer import (
    SET_ID as ORG_CAPABILITY_PRIMER_SET_ID,
    SCHEMA_REVISION as ORG_CAPABILITY_PRIMER_REVISION,
    resolve_markdown as resolve_capability_primer_markdown,
    resolve_order as resolve_capability_primer_order,
)
from tools.graph import settings_ops
from tools.graph.settings_ops import ResolvedSetting, read_owned_set
from tools.graph.capability_chain import (
    CapabilityChainIssue,
    validate_capability_chain,
)
from tools.data_paths import DATA_ROOT, write_in_run_dir

REPO_ROOT = Path(__file__).resolve().parent.parent
#: Root of the dashboard-managed local repositories (``<root>/<org>/<id>``).
#: Same value as ``workspace_manager.LOCAL_WORKSPACE_REPOS_DIR`` (a test
#: asserts they cannot drift).
LOCAL_WORKSPACE_REPOS_ROOT = DATA_ROOT / "workspace-repos"
CAPABILITIES_MOUNT_DIR = "/opt/autonomy/capabilities"

ARTIFACT_PATH_SET_ID = "autonomy.artifact-path"
ARTIFACT_PATH_REVISION = 1

logger = logging.getLogger(__name__)


# ── Setting-event-invalidated cache ──────────────────────────
#
# load_workspaces() and load_org_overrides() each iterate every per-org
# DB and run a Setting read against each one. On a 3-org installation
# that's ~6 SQL fan-outs costing several seconds per call. They were
# being invoked once per row from dashboard DAOs (get_recent_sessions:
# 1000+ rows; session_monitor: ~50; etc.), turning routine endpoints
# into multi-second hangs.
#
# These functions are pure reads of slow-changing Settings, so they're
# memoised process-wide and invalidated by the post-commit
# ``setting.changed`` hook in the dashboard.  An RLock deliberately stays
# held through a rebuild: concurrent request threads then share one rebuild
# instead of stampeding every org DB after an invalidation.
#
# A rebuild reads private groups' rows and so waits for their view's lock,
# and a write into such a group clears these caches while it holds that lock.
# So clearing never waits for _cache_lock: it only counts up, under a lock
# held for nothing else. A snapshot is good for the count its rebuild began
# with, so a change during a rebuild is not lost either.
_cache_lock = threading.RLock()
_count_lock = threading.Lock()
_cache_context: tuple[str, str] | None = None
_workspaces_cache_value: "dict[str, WorkspaceV1] | None" = None
_workspaces_cache_of: int = -1
_workspaces_generation: int = 0
#: Until when the snapshot holds when it couldn't be told how far each
#: organization is trusted; None: until one of its rows changes.
_workspaces_cache_until: float | None = None
UNSETTLED_S = 3.0
_overrides_cache_value: "dict[str, OrgOverride] | None" = None
_overrides_cache_of: int = -1
#: Bumped on every invalidation of ``_overrides_cache_value``. Downstream
#: caches derived from the overrides (org_identity's per-slug identity cache)
#: key on this instead of registering their own invalidation callback, so a
#: new invalidation site cannot forget to notify them — the generation moves
#: and their key changes with it.
_overrides_generation: int = 0


def overrides_generation() -> int:
    """Monotonic counter identifying the current org-override snapshot."""
    return _overrides_generation

_WORKSPACE_COMPOSITION_SET_IDS = frozenset({
    WORKSPACE_SET_ID,
    MOUNT_SET_ID,
    WORKSPACE_CAPABILITY_ENABLE_SET_ID,
    ORG_CAPABILITY_INSTALL_SET_ID,
    CAPABILITY_CONTRACT_SET_ID,
    CAPABILITY_IMPL_SET_ID,
    ORG_CAPABILITY_PRIMER_SET_ID,
    # A private group's workspace, mounts and enables are rows of the pool.
    PRIVATE_ENVELOPE_SET_ID,
    # What an organization's workspaces get here goes by the person's word.
    "autonomy.organization-trust",
    "autonomy.organization-trust.before",
    "autonomy.network.persona",
})


def invalidate_caches() -> None:
    """Drop the in-process workspace + org-override caches.

    Useful for tests and lifecycle boundaries. Production mutations call
    :func:`invalidate_for_setting` from the post-commit event hook.
    """
    _count_up(workspaces=True, overrides=True)


def _count_up(*, workspaces: bool, overrides: bool) -> None:
    """The snapshots so far no longer hold. Waits for no reading of them."""
    global _workspaces_generation, _overrides_generation
    with _count_lock:
        _workspaces_generation += workspaces
        _overrides_generation += overrides


def _ensure_cache_context() -> None:
    """Clear snapshots when the process is explicitly repointed at another DB."""
    global _cache_context
    from tools.graph.cross_org import _orgs_root

    context = (str(_orgs_root()), os.environ.get("GRAPH_DB", ""))
    if context != _cache_context:
        _cache_context = context
        _count_up(workspaces=True, overrides=True)


def invalidate_for_setting(set_id: str) -> None:
    """Invalidate only caches whose composition depends on *set_id*."""
    workspaces, overrides = set_id in _WORKSPACE_COMPOSITION_SET_IDS, set_id == ORG_SET_ID
    if workspaces or overrides:
        _count_up(workspaces=workspaces, overrides=overrides)


class WorkspaceSettingsError(ValueError):
    """Raised when Setting-derived workspace data is missing or malformed."""


class TrustUnknown(organization_trust.CantTell, WorkspaceSettingsError):
    """How far the workspace's organization is trusted can't be told just now."""


class WorkspaceMountError(Exception):
    """Base for mount-resolution failures (missing or unusable host path).

    Both concrete mount errors derive from this so a single ``except
    WorkspaceMountError`` in the session-create handler returns a clean
    error instead of letting the failure escape as an unhandled 500.
    """


class WorkspaceMountMissingError(WorkspaceMountError):
    """A required ``autonomy.workspace.mount#1`` host path is absent.

    Surfaces enough provenance (origin org, state, the exact paths) for
    an operator to find the mount declaration and either populate the
    host path, mark the mount optional, or exclude/override the Setting
    in their own DB.
    """

    def __init__(
        self,
        *,
        mount_key: str,
        origin_org: str | None,
        state: str,
        host_path: str,
        container_path: str,
    ):
        self.mount_key = mount_key
        self.origin_org = origin_org
        self.state = state
        self.host_path = host_path
        self.container_path = container_path
        super().__init__(
            f"Required mount {mount_key!r} from org={origin_org} state={state}: "
            f"host path {host_path!r} does not exist on this machine."
        )


class WorkspaceMountInvalidError(WorkspaceMountError):
    """A mount's declared host path exists but is not usable."""

    def __init__(self, *, mount_key: str, reason: str):
        self.mount_key = mount_key
        self.reason = reason
        super().__init__(f"Invalid mount {mount_key!r}: {reason}")


class WorkspaceMountFrameError(WorkspaceMountInvalidError):
    """This process cannot see/translate the volume needed to answer."""


# ── Typed composition models ────────────────────────────────


_SSH_SCHEME_RE = _re.compile(
    r"^ssh://(?:(?P<user>[^@/]+)@)?(?P<host>[^/:]+)(?::\d+)?(?P<path>/.*)$")
_SCP_RE = _re.compile(r"^(?:(?P<user>[^@/]+)@)?(?P<host>[^/:]+):(?P<path>.+)$")


def split_remote_url(url: str) -> tuple[str | None, str, str]:
    """Split a git remote into ``(user, host, path)``, losing nothing.

    The path keeps its leading slash when it has one — an absolute path on
    the server is a different location from a path relative to the login
    user's home, and dropping the distinction silently repoints the remote.
    A trailing ``.git`` is dropped and re-added on composition.

    Raises ``WorkspaceSettingsError`` for a form that would not survive the
    round trip, rather than storing something that composes back to a
    different remote.
    """
    # A scheme other than ssh:// must be refused explicitly: the scp-style
    # pattern happily reads "https://host/path" as host "https" with the rest
    # as its path, which composes back into nonsense.
    if "://" in url and not url.startswith("ssh://"):
        raise WorkspaceSettingsError(
            f"unrecognized git remote {url!r}: only ssh remotes decompose "
            f"into a user, host and path"
        )
    m = _SSH_SCHEME_RE.match(url) or _SCP_RE.match(url)
    if not m:
        raise WorkspaceSettingsError(
            f"unrecognized git remote {url!r}: expected user@host:path, "
            f"ssh://user@host/path, or an absolute local path"
        )
    path = m.group("path")
    if path.endswith(".git"):
        path = path[:-4]
    return m.group("user"), m.group("host"), path


@dataclass(frozen=True)
class RepoMount:
    """Git repo mount spec from the workspace Setting payload.

    ``host`` and ``repo`` are stored; the clone URL is composed from them.
    A credential is keyed by host, so storing the host is what lets the
    reference be a plain value instead of something parsed back out of a
    URL at the moment it is needed.

    """
    host: str | None
    repo: str | None
    mount: str
    user: str | None = None
    local_path: str | None = None
    writable: bool = False
    #: True when the row declared ``local: true`` (the workspace's
    #: dashboard-managed local repository). ``local_path`` then carries
    #: the NODE-resolved absolute path
    #: (``LOCAL_WORKSPACE_REPOS_ROOT/<org>/<workspace-id>``) so every
    #: downstream consumer of ``url`` / ``local_path`` works unchanged;
    #: this flag records the portable declaration for provenance.
    local: bool = False

    @property
    def url(self) -> str:
        """The clone URL, composed from whichever form names the repository.

        The login user is part of a remote's address, so it is stored; it is
        ``git`` on every hosted forge and something else on a private server.
        An absolute path is a path on that server and takes the ``ssh://``
        form; a relative one is relative to the login user's home and takes
        the scp-style form. Choosing between them by looking at the path is
        what keeps both round-trips exact.
        """
        if self.local_path:
            return self.local_path
        user = self.user or "git"
        if str(self.repo).startswith("/"):
            return f"ssh://{user}@{self.host}{self.repo}.git"
        return f"{user}@{self.host}:{self.repo}.git"

    @classmethod
    def from_url(cls, url: str, **kwargs: Any) -> "RepoMount":
        """Build one from a clone URL, splitting it into the stored form.

        For callers that genuinely hold a URL and nothing else. The stored
        shape is host and repo -- or a local path -- so the split happens
        once, here, rather than at every read.
        """
        if url.startswith("/"):
            return cls(host=None, repo=None, local_path=url, **kwargs)
        user, host, path = split_remote_url(url)
        return cls(host=host, repo=path, user=user, **kwargs)


def _vault_link_key(org: str, vault: str) -> str:
    from tools.graph.schemas.workspace import vault_link_key

    return vault_link_key(org, vault)


@dataclass(frozen=True)
class VaultLink:
    """A secret file the workspace reads, from the operator's audited vault
    (``vault_links`` on the workspace row, auto-2eqpb). ``key`` is the
    audited-tier key, derived from the org that carried the row -- never
    from the payload -- exactly as the write side names it:
    ``<org>:<vault>``, or the bare name for the operator's own store.
    The launcher delivers it into /run/secrets and links it at ``path``."""
    key: str
    vault: str
    path: str


@dataclass(frozen=True)
class OrgOverride:
    """Operator-local override of an org's published canonical identity.

    Per-field — any field left ``None`` falls through to the canonical
    identity and then to a deterministic generated fallback. See
    ``graph://497cdc20-d43``.
    """
    slug: str
    name: str | None = None
    byline: str | None = None
    color: str | None = None
    favicon: str | None = None
    # Portable compact icon (auto-j1y0z): a bounded 64x64 WebP ``data:`` URI
    # stored on the org's own ``autonomy.org#3`` row. Preferred over the
    # legacy ``favicon`` path/URL as the compact presentation, which remains a
    # read-compatible fallback during migration.
    icon_data_uri: str | None = None


@dataclass(frozen=True)
class CapabilityToolTarget:
    """Stable runtime mount + command surface for a capability bundle.

    Built from the optional ``tool_target`` field on
    ``autonomy.capability.impl#1``. ``source`` is a repo-local path that
    holds the tool subtree; ``target`` is the absolute container path
    where the launcher mounts that subtree (e.g. ``/opt/jira-tools``).
    ``expose_commands`` lists bare command names the launcher should make
    available on PATH via shim scripts so ``jira-read``, ``jira-comment``,
    etc. resolve without the agent guessing the install layout.
    """
    source: str
    target: str
    expose_commands: tuple[str, ...] = ()


@dataclass(frozen=True)
class MaterializedCapability:
    """A capability resolved for a workspace and ready to materialize at launch.

    Composed from the ``autonomy.workspace.capability.enable#1`` →
    ``autonomy.org.capability.install#1`` → ``autonomy.capability.impl#1``
    chain established in ``auto-0ase8`` (see graph://86e04207-a25). Carries
    every field the launcher and primer renderer need so the runtime does
    not have to walk the chain a second time.

    Path fields are repo-local (validated at the schema layer); the
    launcher resolves them against ``REPO_ROOT`` to produce host paths.
    ``mount_target`` is the canonical container path for the package root
    (``/opt/autonomy/capabilities/<impl-slug>``).

    ``tool_target`` (when present) carries a ``CapabilityToolTarget``
    describing where the implementation's tool subtree should land inside
    the container plus which commands the launcher should expose on PATH.
    """
    contract: str
    contract_version: int
    implementation: str
    implementation_version: int
    delivery_mode: str
    package_root: str
    mount_target: str
    required_env: tuple[str, ...] = ()
    required_secret_files: tuple[str, ...] = ()
    tool_paths: tuple[str, ...] = ()
    tool_target: CapabilityToolTarget | None = None
    primer_path: str | None = None
    skill_path: str | None = None
    env_bindings: dict[str, str] = field(default_factory=dict)
    secret_file_bindings: dict[str, str] = field(default_factory=dict)
    # ``workspace_overrides`` from the enable Setting — workspace-local
    # data the projections layer on top of the org install (e.g. the
    # issue_tracker named queries the primer renders).
    workspace_overrides: dict = field(default_factory=dict)
    # Additive organization-owned guidance composed from
    # ``autonomy.org.capability.primer#1``. The implementation's checked-in
    # primer/skill remains the portable base; this carries provider-instance
    # field ids, workflow rules, and similar org-local context.
    org_primer: str = ""


@dataclass(frozen=True)
class WorkspaceV1:
    """Composed workspace config — one ``autonomy.workspace#1`` Setting
    plus its attached mount Settings, its vault links, and the owning org slug.

    Field names match the legacy ``ProjectConfig`` surface so existing
    consumers (dispatcher, session launcher, primer renderer, dashboard)
    read the same attributes. ``mounts`` carries resolved
    ``autonomy.workspace.mount#1`` Settings keyed by composite key
    (``<workspace-id>:<mount-name>``) so consumers can inspect
    origin/state for error reporting without re-querying.

    ``capabilities`` carries every enabled capability resolved through
    the workspace-enable / org-install / impl chain (see
    :func:`resolve_capabilities`). Sorted by contract name for stable
    ordering across launches and primer renders.
    ``capability_issues`` keeps broken enabled chains attached to their own
    workspace so readiness can report them without hiding healthy workspaces.
    Launch is deliberately fail-open: invalid capabilities are omitted while
    the base workspace remains available.
    """
    id: str
    name: str
    description: str
    image: str
    graph_project: str
    harness: str = "claude"
    model: str | None = None
    repos: tuple[RepoMount, ...] = ()
    working_dir: str | None = None
    needs_nested_docker: bool = False
    session_runtime: str | None = None
    network_host: bool = True
    #: MiB each session container may use; None for the machine's default.
    memory_limit_mib: int | None = None
    default_tags: tuple[str, ...] = ()
    dispatch_labels: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    env_from_host: tuple[str, ...] = ()
    vault_links: tuple[VaultLink, ...] = ()
    mounts: dict[str, ResolvedSetting] = field(default_factory=dict)
    capabilities: tuple[MaterializedCapability, ...] = ()
    capability_issues: tuple[CapabilityChainIssue, ...] = ()
    #: Stated reason for mounting the LIVE host platform checkout (with its
    #: data/) instead of the default git snapshot. ``None`` = snapshot (the
    #: default for every workspace). Set only via the explicit
    #: ``host_root_mount.reason`` Setting field — never inferred.
    host_root_mount_reason: str | None = None
    #: Who may launch it and so whose secrets it may use (graph://912cc9da-fb3
    #: §2e, R2): None for the organization, else the id of the private group
    #: the row lives in. Placement decides it, never a payload field.
    audience: str | None = None

    def __post_init__(self) -> None:
        if self.session_runtime is None:
            object.__setattr__(
                self,
                "session_runtime",
                "privileged" if self.needs_nested_docker else "standard",
            )

    @property
    def dind(self) -> bool:
        """Deprecated compatibility alias for ``needs_nested_docker``."""
        return self.needs_nested_docker


# ── Setting payload → typed model helpers ──────────────────


def resolve_local_repo_path(org: str, workspace_id: str) -> Path:
    """Node-frame home of a ``local: true`` repo: ``<root>/<org>/<id>``.

    Both components are held to the managed store's strict slug (``org``
    comes from DB routing, ``workspace_id`` is the Setting key) so a
    malformed value can never compose a path outside the store.
    """
    for label, value in (("org", org), ("workspace_id", workspace_id)):
        if not isinstance(value, str) or not LOCAL_REPO_NAME_RE.fullmatch(value):
            raise WorkspaceSettingsError(
                f"invalid local workspace repository {label}: {value!r}"
            )
    return LOCAL_WORKSPACE_REPOS_ROOT / org / workspace_id


def _parse_repo(
    raw: Any, workspace_id: str, idx: int, org: str | None = None,
) -> RepoMount:
    if not isinstance(raw, dict):
        raise WorkspaceSettingsError(
            f"workspace {workspace_id!r}: repos[{idx}] must be a mapping"
        )
    for key in ("mount",):
        if key not in raw:
            raise WorkspaceSettingsError(
                f"workspace {workspace_id!r}: repos[{idx}] missing {key!r}"
            )
    for dead in ("local_path", "base_source"):
        if raw.get(dead):
            # The field was deleted from the schema; resolving it would
            # apply a machine path that is wrong everywhere but one
            # computer. Refuse by name so the row gets rewritten.
            raise WorkspaceSettingsError(
                f"workspace {workspace_id!r}: repos[{idx}].{dead} was "
                f"deleted — rewrite the row to 'local: true' or "
                f"'host'+'repo'"
            )
    for part in ("host", "user"):
        if raw.get(part) and not _re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", str(raw[part])):
            raise WorkspaceSettingsError(
                f"workspace {workspace_id!r}: repos[{idx}].{part} is a plain name"
            )
    local = raw.get("local") is True
    local_path: str | None = None
    if local:
        # Portable form: the row names no location. Resolve on THIS node
        # from the owning org, the workspace id, and the node's own store
        # root; the launcher creates the bare repo at first launch.
        if not org:
            raise WorkspaceSettingsError(
                f"workspace {workspace_id!r}: repos[{idx}] declares "
                f"'local: true' but has no owning org to resolve under"
            )
        local_path = str(resolve_local_repo_path(org, workspace_id))
    return RepoMount(
        host=str(raw["host"]) if raw.get("host") else None,
        repo=str(raw["repo"]) if raw.get("repo") else None,
        user=str(raw["user"]) if raw.get("user") else None,
        local_path=local_path,
        mount=str(raw["mount"]),
        writable=bool(raw.get("writable", False)),
        local=local,
    )


#: An image as its writer names it: ``<organization>/<workspace>``, no registry
#: and no tag, as image_builder.derive_image_name makes it.
_WORKSPACE_IMAGE = _re.compile(r"([a-z0-9][a-z0-9_-]*)/([A-Za-z0-9][A-Za-z0-9_.-]*)")
#: Where a Dockerfile names an image: FROM, ``--from=`` and a mount's ``from=``.
_NAMED_IMAGE = _re.compile(
    r"^(\s*FROM\s+(?:--\S+\s+)*|\s*(?:COPY|ADD)\b.*?\s--from=|\s*RUN\s.*?--mount=\S*?\bfrom=)([^\s,]+)",
    _re.IGNORECASE | _re.MULTILINE)


def own_images(org: str | None) -> dict[str, str]:
    """``{image as a shared row names it: as it is built here}`` for the images
    that *org*'s workspaces build, where a row's writer calls *org* otherwise.

    A writer's name is known from the rows themselves: a workspace that starts
    ``<name>/<workspace>``, where *org* builds that workspace's image, and not
    on an image of that very name. All else is somebody else's image. Empty
    where every row uses this computer's name, and for the personal store."""
    if not org or org in ("personal", "machine"):
        return {}
    recipes = {m.key: (m.payload or {}).get("dockerfile")
               for m in ops.read_set(PROVISION_SET_ID, org=org, peers=[]).members}
    recipes = {key: text for key, text in recipes.items() if text}
    names = set()
    for member in ops.read_set(WORKSPACE_SET_ID, org=org, peers=[]).members if recipes else ():
        image = (member.payload or {}).get("image")
        said = _WORKSPACE_IMAGE.fullmatch(image) if isinstance(image, str) else None
        if said and said[1] != org and said[2] in recipes and image not in {
                m[2] for m in _NAMED_IMAGE.finditer(recipes[said[2]])}:
            names.add(said[1])
    return {f"{name}/{key}": f"{org}/{key}" for name in names for key in recipes}


def _names_another(image: object, org: str | None) -> bool:
    said = _WORKSPACE_IMAGE.fullmatch(image) if isinstance(image, str) else None
    return said is not None and said[1] != org


def image_here(image: object, org: str | None) -> object:
    """*image* of a workspace of *org*, as it is called on this computer."""
    return own_images(org).get(image, image) if _names_another(image, org) else image


def _dockerfile_here(dockerfile: str, workspace_id: str, org: str | None) -> str:
    """*dockerfile* with the organization's own images as they are called here."""
    if not any(_names_another(m[2], org) for m in _NAMED_IMAGE.finditer(dockerfile)):
        return dockerfile
    own = {said: here for said, here in own_images(org).items() if here != f"{org}/{workspace_id}"}
    return _NAMED_IMAGE.sub(lambda m: m[1] + own.get(m[2], m[2]), dockerfile)


def _source_here(value: str, org: str | None) -> str:
    """An env value of *org*'s row: a ``credential:<org>:<name>`` with this
    computer's name for *org* (github_credential.entry_here), else as it is."""
    if not org or not value.startswith(CREDENTIAL_ENV_PREFIX):
        return value
    return CREDENTIAL_ENV_PREFIX + entry_here(value[len(CREDENTIAL_ENV_PREFIX):].strip(), org)


def _workspace_from_setting(
    setting_payload: dict,
    workspace_id: str,
    graph_project: str,
    mounts: dict[str, ResolvedSetting],
    capabilities: tuple[MaterializedCapability, ...] = (),
    capability_issues: tuple[CapabilityChainIssue, ...] = (),
) -> WorkspaceV1:
    """Compose a :class:`WorkspaceV1` from a resolved Setting payload.

    ``graph_project`` is determined by which org DB carried the Setting
    (see :func:`load_workspaces`), since the ``autonomy.workspace#1`` schema
    does not replicate that field in the payload.
    """
    image = setting_payload.get("image")
    if not isinstance(image, str) or not image:
        raise WorkspaceSettingsError(
            f"workspace {workspace_id!r}: payload missing 'image'"
        )
    repos_raw = setting_payload.get("repos") or []
    repos = tuple(
        _parse_repo(r, workspace_id, i, graph_project)
        for i, r in enumerate(repos_raw)
    )
    env_raw = setting_payload.get("env") or {}
    env = {str(k): _source_here(str(v), graph_project) for k, v in env_raw.items()}
    capabilities = tuple(
        replace(cap, env_bindings={k: _source_here(v, graph_project) for k, v in cap.env_bindings.items()})
        for cap in capabilities)
    harness = setting_payload.get("harness") or "claude"
    if not isinstance(harness, str) or harness not in {"claude", "codex", "grok"}:
        raise WorkspaceSettingsError(
            f"workspace {workspace_id!r}: invalid harness {harness!r}"
        )
    model_raw = setting_payload.get("model")
    model = model_raw if isinstance(model_raw, str) and model_raw else None
    needs_nested_docker = bool(
        setting_payload.get(
            "needs_nested_docker",
            setting_payload.get("dind", False),
        )
    )
    runtime_raw = setting_payload.get("session_runtime")
    session_runtime = (
        str(runtime_raw)
        if runtime_raw
        else ("privileged" if needs_nested_docker else "standard")
    )
    host_root_raw = setting_payload.get("host_root_mount")
    host_root_mount_reason: str | None = None
    if host_root_raw is not None:
        reason = (
            host_root_raw.get("reason") if isinstance(host_root_raw, dict) else None
        )
        if not isinstance(reason, str) or not reason.strip():
            raise WorkspaceSettingsError(
                f"workspace {workspace_id!r}: host_root_mount requires a "
                "non-empty 'reason' string"
            )
        host_root_mount_reason = reason.strip()
    return WorkspaceV1(
        id=workspace_id,
        name=str(setting_payload.get("name") or workspace_id),
        description=str(setting_payload.get("description") or ""),
        image=image,
        graph_project=graph_project,
        harness=harness,
        model=model,
        repos=repos,
        working_dir=(setting_payload.get("working_dir") or None),
        needs_nested_docker=needs_nested_docker,
        session_runtime=session_runtime,
        # Default mirrors the schema (False). Every stored row now states
        # network_host explicitly, so this fallback governs only rows created
        # in future -- where host networking, being a privilege, is off unless
        # asked for. It previously defaulted True, which granted host
        # networking to any workspace that simply omitted the field.
        network_host=bool(setting_payload.get("network_host", False)),
        memory_limit_mib=setting_payload.get("memory_limit_mib"),
        default_tags=tuple(str(t) for t in (setting_payload.get("tags") or ())),
        dispatch_labels=tuple(
            str(l) for l in (setting_payload.get("dispatch_labels") or ())
        ),
        env=env,
        env_from_host=tuple(
            str(v) for v in (setting_payload.get("env_from_host") or ())
        ),
        vault_links=tuple(
            VaultLink(
                key=_vault_link_key(graph_project, link["vault"]),
                vault=str(link["vault"]), path=str(link["path"]),
            )
            for link in (setting_payload.get("vault_links") or ())
            if isinstance(link, dict) and link.get("vault") and link.get("path")
        ),
        mounts=mounts,
        capabilities=capabilities,
        capability_issues=capability_issues,
        host_root_mount_reason=host_root_mount_reason,
    )


PROVISION_SET_ID = "autonomy.workspace.provision"


def resolve_provision(workspace_id: str, *, org: str | None) -> dict:
    """Merged ``autonomy.workspace.provision#1`` payload for a workspace.

    The org row is the shared definition; a personal-store row under the
    same key shadows it PER FIELD (present fields win, absent fields fall
    through). This deliberate second read is the only personal-override
    channel — the set's publication band pins ``max=curated``, so a
    personal or machine row can never enter a federated resolution.
    """
    merged: dict[str, Any] = {}
    stores = [org] if org == "personal" else [org, "personal"]
    for store in stores:
        row = ops.read_set_key(
            PROVISION_SET_ID, workspace_id, org=store, peers=[],
        )
        payload = (row or {}).get("payload") or {}
        for name, value in payload.items():
            if value is not None:
                merged[name] = value
    if isinstance(merged.get("dockerfile"), str):
        merged["dockerfile"] = _dockerfile_here(merged["dockerfile"], workspace_id, org)
    return merged


def materialize_startup_script(proj, run_dir: Path) -> Path | None:
    """The host path to mount read-only at ``/startup.sh``, or None.

    A provision row's ``startup_script`` is written to the session's run
    dir; no row, no startup script. (The legacy repo-relative ``startup``
    path field is dead: every workspace that had one was ported to
    ``autonomy.workspace.provision`` on 2026-08-28 and proven with a real
    launch.)
    """
    content = resolve_provision(
        proj.id, org=proj.graph_project,
    ).get("startup_script")
    if not content:
        return None
    return write_in_run_dir(run_dir, "startup.sh", content, mode=0o755)


def load_mounts(
    workspace_id: str, *, org: str | None = None,
) -> dict[str, ResolvedSetting]:
    """Return the :class:`WorkspaceMountV5` Settings for *workspace_id*.

    Reads ``autonomy.workspace.mount#5`` (rev 3's fields; a mirror is the folder's fact) with
    composite-key prefix ``<workspace-id>:`` and validates each payload
    through :class:`WorkspaceMountV5`. The returned dict maps composite key
    (``<workspace-id>:<mount-name>``) to the resolved Setting so
    consumers can inspect ``payload`` (typed), ``state``, and ``org``
    without re-querying. Missing schema registration returns an empty
    dict (mount declaration is optional per workspace).
    """
    if get_schema(MOUNT_SET_ID, MOUNT_REVISION_5) is None:
        return {}
    # Rev 3: guarded subpath, or machine-located (no source stored; the
    # machine's own artifact-path row locates it). host_path is deleted; a
    # straggler row fails rev-3 validation loudly instead of resolving a
    # machine path.
    return ops.read_set(
        MOUNT_SET_ID,
        org=org,
        peers=[],
        target_revision=MOUNT_REVISION_5,
        prefix=workspace_id,
        model=WorkspaceMountV5,
    ).to_dict()


def _mounts_by_workspace(
    workspace_ids: set[str], *, org: str | None, group_id: str | None = None,
) -> dict[str, dict[str, ResolvedSetting]]:
    """Resolve mounts for many workspaces with one Set read: the
    organization's rows, or a private group's own rows for its workspaces."""
    grouped: dict[str, dict[str, ResolvedSetting]] = {
        wid: {} for wid in workspace_ids
    }
    if get_schema(MOUNT_SET_ID, MOUNT_REVISION_5) is None:
        return grouped
    if group_id is not None:
        members = [m for _gid, m in settings_ops.read_private_set(
            org, MOUNT_SET_ID, group_id=group_id,
            target_revision=MOUNT_REVISION_5, model=WorkspaceMountV5)]
    else:
        members = ops.read_set(
            MOUNT_SET_ID, org=org, peers=[],
            target_revision=MOUNT_REVISION_5, model=WorkspaceMountV5,
        ).members
    for member in members:
        workspace_id, separator, _ = member.key.partition(":")
        if separator and workspace_id in grouped:
            grouped[workspace_id][member.key] = member
    return grouped


def _impl_slug(name: str) -> str:
    """Convert an implementation name like ``autonomy/github`` to a path slug.

    Slashes become hyphens so the value is safe to splice into a container
    path (``/opt/autonomy/capabilities/<slug>``) without shell-quoting or
    nested-directory surprises.
    """
    return name.replace("/", "-")


def _impl_mount_target(name: str) -> str:
    """Container path where an implementation's package root is mounted."""
    return f"{CAPABILITIES_MOUNT_DIR}/{_impl_slug(name)}"


def _read_capability_impls(*, org: str | None) -> dict[str, dict]:
    """Return every visible ``autonomy.capability.impl#1`` keyed by name.

    Implementations are typically published in a sharing org and consumed
    by every org that installs them, so peers stay enabled (the default
    cross-org read path) — only canonical/published rows surface from
    peers (graph://bcce359d-a1d). What ships with this software goes before
    a peer's, and the organization's own before both.
    """
    if get_schema(CAPABILITY_IMPL_SET_ID, CAPABILITY_IMPL_REVISION) is None:
        return {}
    out: dict[str, dict] = {}
    # A row counts only at the key it names, and the reading org's own rows
    # are read last so they win over any peer's, whatever its state (E5).
    visible, own = _visible_then_own(CAPABILITY_IMPL_SET_ID, org)
    for members in (visible, None, own):
        if members is None:
            out.update(shipped_implementations())
            continue
        for m in members:
            name = m.payload.get("name")
            if isinstance(name, str) and name == m.key:
                out[name] = m.payload
    return out


def _visible_then_own(set_id: str, org: str | None) -> tuple:
    """Members visible to *org* (peers included), then *org*'s own members.
    A peer row at the same key wins the cross-org read by publication
    state; reading the own rows second lets the caller apply them over it."""
    return (
        ops.read_set(set_id, org=org).members,
        read_owned_set(set_id, org=org).members,
    )


def _read_capability_contracts(*, org: str | None) -> dict[str, dict]:
    """Return visible capability contracts keyed by their stable name; the
    same order as :func:`_read_capability_impls`."""
    if get_schema(CAPABILITY_CONTRACT_SET_ID, CAPABILITY_CONTRACT_REVISION) is None:
        return {}
    visible, own = _visible_then_own(CAPABILITY_CONTRACT_SET_ID, org)
    out = {member.key: member.payload for member in visible}
    out.update(shipped_contracts())
    out.update((member.key, member.payload) for member in own)  # own rows win (E6)
    return out


def _materialize_tool_target(payload: Any) -> CapabilityToolTarget | None:
    """Build a :class:`CapabilityToolTarget` from a validated impl payload."""
    if not isinstance(payload, dict):
        return None
    source = payload.get("source")
    target = payload.get("target")
    if not isinstance(source, str) or not isinstance(target, str):
        return None
    expose = payload.get("expose_commands") or ()
    return CapabilityToolTarget(
        source=source,
        target=target,
        expose_commands=tuple(str(c) for c in expose),
    )


def _materialize_capability(
    contract: str,
    enable_payload: dict,
    install_payload: dict,
    impl_payload: dict,
    org_primer: str = "",
) -> MaterializedCapability:
    """Build a :class:`MaterializedCapability` from validated chain payloads."""
    contract_version = enable_payload.get("contract_version")
    if contract_version is None:
        contract_version = install_payload.get("contract_version")
    impl_name = impl_payload["name"]
    return MaterializedCapability(
        contract=contract,
        contract_version=int(contract_version),
        implementation=impl_name,
        implementation_version=int(impl_payload["version"]),
        delivery_mode=str(impl_payload["delivery_mode"]),
        package_root=str(impl_payload["package_root"]),
        mount_target=_impl_mount_target(impl_name),
        required_env=tuple(str(e) for e in impl_payload.get("required_env", ())),
        required_secret_files=tuple(
            str(s) for s in impl_payload.get("required_secret_files", ())
        ),
        tool_paths=tuple(str(p) for p in impl_payload.get("tool_paths", ())),
        tool_target=_materialize_tool_target(impl_payload.get("tool_target")),
        primer_path=(impl_payload.get("primer_path") or None),
        skill_path=(impl_payload.get("skill_path") or None),
        env_bindings={
            str(k): str(v)
            for k, v in (install_payload.get("env_bindings") or {}).items()
        },
        secret_file_bindings={
            str(k): str(v)
            for k, v in (install_payload.get("secret_file_bindings") or {}).items()
        },
        workspace_overrides=(
            enable_payload.get("workspace_overrides")
            if isinstance(enable_payload.get("workspace_overrides"), dict)
            else {}
        ),
        org_primer=org_primer,
    )


def _org_capability_primers(*, org: str | None) -> dict[str, str]:
    """Return composed org guidance keyed by capability implementation.

    Rows are read only from the workspace's owning organization.  A bare
    implementation key and any ``<implementation>:<block>`` rows compose in
    the same deterministic order as workspace/org primer blocks.
    """
    if get_schema(
        ORG_CAPABILITY_PRIMER_SET_ID,
        ORG_CAPABILITY_PRIMER_REVISION,
    ) is None:
        return {}
    members = ops.read_set(
        ORG_CAPABILITY_PRIMER_SET_ID,
        org=org,
        peers=[],
        target_revision=ORG_CAPABILITY_PRIMER_REVISION,
    ).members
    grouped: dict[str, list[tuple[int, str, str]]] = {}
    for member in members:
        implementation = member.key.split(":", 1)[0]
        # Implementation ids contain a slash but not a colon. Reject malformed
        # keys rather than creating an unaddressable supplement.
        if not implementation:
            continue
        body = resolve_capability_primer_markdown(
            member.payload if isinstance(member.payload, dict) else None
        ).rstrip()
        if not body.strip():
            continue
        grouped.setdefault(implementation, []).append((
            resolve_capability_primer_order(member.payload),
            member.key,
            body,
        ))
    return {
        implementation: "\n\n".join(
            body for _, _, body in sorted(blocks, key=lambda row: (row[0], row[1]))
        )
        for implementation, blocks in grouped.items()
    }


def resolve_capabilities(
    workspace_id: str, *, org: str | None = None,
) -> tuple[MaterializedCapability, ...]:
    """Resolve every enabled capability for *workspace_id*.

    Walks the schema chain established by ``auto-0ase8``:

    1. ``autonomy.workspace.capability.enable#1`` Settings whose key is
       ``<workspace_id>:<contract>`` (workspace-scoped enables).
    2. The matching ``autonomy.org.capability.install#1`` row in the
       workspace's org (keyed by ``<contract>``) — picks the
       implementation.
    3. ``autonomy.capability.impl#1`` payload referenced by the install,
       resolved across orgs (impls are typically published from a
       sharing org and consumed everywhere).

    Returns a stable, contract-name-sorted tuple. A capability is active only
    with an enable row: an org install alone enables nothing, and an enable
    row with ``enabled: false`` is dropped. Both rows are read from the
    workspace's own organization only (no peers), so a capability is never
    enabled for one member or machine (graph://b33eb158-860). An enabled but incomplete or version-inconsistent
    chain is omitted and logged. The shared validator still exposes the issue
    to workspace readiness, but capability configuration must never make the
    base workspace impossible to launch.
    """
    if get_schema(
        WORKSPACE_CAPABILITY_ENABLE_SET_ID,
        WORKSPACE_CAPABILITY_ENABLE_REVISION,
    ) is None:
        return ()
    enable_members = ops.read_set(
        WORKSPACE_CAPABILITY_ENABLE_SET_ID,
        org=org, peers=[], prefix=workspace_id,
    ).members
    if not enable_members:
        return ()

    install_members = (
        ops.read_set(
            ORG_CAPABILITY_INSTALL_SET_ID, org=org, peers=[],
        ).members
        if get_schema(
            ORG_CAPABILITY_INSTALL_SET_ID,
            ORG_CAPABILITY_INSTALL_REVISION,
        ) is not None
        else ()
    )
    install_by_contract: dict[str, dict] = {
        m.key: m.payload for m in install_members
    }

    impls = _read_capability_impls(org=org)
    contracts = _read_capability_contracts(org=org)
    org_primers = _org_capability_primers(org=org)
    capabilities, issues = _resolve_capabilities_from_members(
        workspace_id, enable_members, install_by_contract, contracts, impls,
        org_primers,
    )
    if issues:
        logger.warning(
            "workspace %s: omitting %d invalid enabled capability chain(s); "
            "base workspace launch remains available: %s",
            workspace_id,
            len(issues),
            "; ".join(issue.detail for issue in issues),
        )
    return capabilities


def _resolve_capabilities_from_members(
    workspace_id: str,
    enable_members: list[ResolvedSetting] | tuple[ResolvedSetting, ...],
    install_by_contract: dict[str, dict],
    contracts: dict[str, dict],
    impls: dict[str, dict],
    org_primers: dict[str, str] | None = None,
) -> tuple[tuple[MaterializedCapability, ...], tuple[CapabilityChainIssue, ...]]:
    """Evaluate one workspace from already-loaded capability Sets."""
    out: list[MaterializedCapability] = []
    broken: list[CapabilityChainIssue] = []
    prefix = f"{workspace_id}:"
    for em in enable_members:
        if not em.key.startswith(prefix):
            continue
        contract_name = em.key[len(prefix):]
        if not contract_name:
            continue
        enable_payload = em.payload
        if enable_payload.get("enabled", True) is False:
            continue
        install = install_by_contract.get(contract_name)
        impl_name = install.get("implementation") if install else None
        chain, issues = validate_capability_chain(
            contract_key=contract_name,
            enable=enable_payload,
            contract=contracts.get(contract_name),
            install=install,
            implementation=(impls.get(impl_name) if isinstance(impl_name, str) else None),
        )
        if issues:
            broken.extend(issues)
            continue
        if chain is None:
            continue
        install = dict(chain.install)
        impl_payload = dict(chain.implementation)
        out.append(_materialize_capability(
            contract_name,
            enable_payload,
            install,
            impl_payload,
            (org_primers or {}).get(impl_name, ""),
        ))
    out.sort(key=lambda c: c.contract)
    return tuple(out), tuple(broken)


def _capabilities_by_workspace(
    workspace_ids: set[str], *, org: str | None, group_id: str | None = None,
) -> tuple[
    dict[str, tuple[MaterializedCapability, ...]],
    dict[str, tuple[CapabilityChainIssue, ...]],
]:
    """Resolve capability chains for many workspaces once per org. A
    private group's workspaces read the group's own enable rows; installs,
    implementations, contracts and primers are the organization's."""
    empty = {workspace_id: () for workspace_id in workspace_ids}
    if get_schema(
        WORKSPACE_CAPABILITY_ENABLE_SET_ID,
        WORKSPACE_CAPABILITY_ENABLE_REVISION,
    ) is None:
        return empty, dict(empty)
    if group_id is not None:
        enable_members = [m for _gid, m in settings_ops.read_private_set(
            org, WORKSPACE_CAPABILITY_ENABLE_SET_ID, group_id=group_id)]
    else:
        enable_members = ops.read_set(
            WORKSPACE_CAPABILITY_ENABLE_SET_ID, org=org, peers=[],
        ).members
    grouped: dict[str, list[ResolvedSetting]] = {
        workspace_id: [] for workspace_id in workspace_ids
    }
    for member in enable_members:
        workspace_id, separator, _ = member.key.partition(":")
        if separator and workspace_id in grouped:
            grouped[workspace_id].append(member)
    if not any(grouped.values()):
        return empty, dict(empty)
    install_by_contract = (
        {
            member.key: member.payload
            for member in ops.read_set(
                ORG_CAPABILITY_INSTALL_SET_ID, org=org, peers=[],
            ).members
        }
        if get_schema(
            ORG_CAPABILITY_INSTALL_SET_ID,
            ORG_CAPABILITY_INSTALL_REVISION,
        ) is not None
        else {}
    )
    impls = _read_capability_impls(org=org)
    contracts = _read_capability_contracts(org=org)
    org_primers = _org_capability_primers(org=org)
    evaluated = {
        workspace_id: _resolve_capabilities_from_members(
            workspace_id, members, install_by_contract, contracts, impls,
            org_primers,
        )
        for workspace_id, members in grouped.items()
    }
    return (
        {workspace_id: result[0] for workspace_id, result in evaluated.items()},
        {workspace_id: result[1] for workspace_id, result in evaluated.items()},
    )


def _compose_workspaces(
    members: list[ResolvedSetting] | tuple[ResolvedSetting, ...],
    *,
    org: str | None,
    graph_project: str | None = None,
    group_id: str | None = None,
) -> dict[str, WorkspaceV1]:
    """Compose a workspace Set using one read per dependent Set; with
    *group_id*, a private group's workspaces from the group's own rows."""
    if not members:
        return {}
    workspace_ids = {member.key for member in members}
    mounts = _mounts_by_workspace(workspace_ids, org=org, group_id=group_id)
    capabilities, capability_issues = _capabilities_by_workspace(
        workspace_ids, org=org, group_id=group_id,
    )
    out: dict[str, WorkspaceV1] = {}
    images: dict[str, dict[str, str]] = {}  # read once for each organization
    for member in members:
        owner = graph_project if graph_project is not None else member.org or ""
        payload = member.payload
        if _names_another(payload.get("image"), owner):
            if owner not in images:
                images[owner] = own_images(owner)
            payload = {**payload, "image": images[owner].get(payload["image"], payload["image"])}
        try:
            out[member.key] = _workspace_from_setting(
                payload,
                workspace_id=member.key,
                graph_project=owner,
                mounts=mounts[member.key],
                capabilities=capabilities[member.key],
                capability_issues=capability_issues[member.key],
            )
            if group_id is not None:
                out[member.key] = replace(out[member.key], audience=group_id)
        except WorkspaceSettingsError as exc:
            # One malformed row darkens ITS workspace, never the fleet: a
            # straggler carrying a deleted machine-path field must fail its
            # own launch loudly, not take down load_workspaces() — which the
            # dashboard startup path and every session list depend on.
            logger.error(
                "workspace %s dropped from composition: %s", member.key, exc,
            )
    return out


def _workspaces_in_org(slug: str, *, brought: bool = False) -> dict[str, WorkspaceV1]:
    """The workspaces of *slug*, each as it runs on this computer
    (organization_trust.py); :class:`TrustUnknown` when that can't be told.
    *brought*: for a start whose keys another member brings along."""
    out = _rows_in_org(slug)
    try:
        full = organization_trust.is_full(slug)
    except organization_trust.CantTell as exc:
        raise TrustUnknown(slug) from exc
    return out if full else {wid: organization_trust.boxed(workspace, brought=brought) for wid, workspace in out.items()}


def _rows_in_org(slug: str) -> dict[str, WorkspaceV1]:
    """Read every ``autonomy.workspace#1`` owned by *slug* + attach its mounts.

    A workspace is one row of the organization that owns it. ``peers=
    ["personal"]`` contributes nothing for another organization's workspace:
    the set's publication band is raw-only, and a peer contributes only
    published/canonical rows, so no personal-store row overrides a field of a
    shared workspace (``graph set override`` on one rewrites the shared row
    for every member). Personal.db owns the operator's private workspaces,
    discovered when ``slug`` itself is ``personal``. What varies per member or
    machine (vault-resolved ``credential:`` env values, ``env_from_host``,
    mount locations, provision, the machine primer) has its own channel:
    graph://b33eb158-860.
    """
    members = ops.read_set(
        WORKSPACE_SET_ID, org=slug, peers=["personal"],
        target_revision=WORKSPACE_REVISION_2,
    ).members
    out = _compose_workspaces(members, org=slug, graph_project=slug)
    # A private group's workspaces live inside the group (graph://912cc9da-fb3
    # §2b): only a member's dashboard, holding the group's view, reads them.
    # Ids are not refused across audiences, so on a member's dashboard a
    # group's workspace shadows an organization workspace of the same id (and
    # a later group, in group-id order, an earlier one's).
    by_group: dict[str, list[ResolvedSetting]] = {}
    for group_id, member in settings_ops.read_private_set(
            slug, WORKSPACE_SET_ID, target_revision=WORKSPACE_REVISION_2):
        by_group.setdefault(group_id, []).append(member)
    for group_id, group_members in sorted(by_group.items()):
        out.update(_compose_workspaces(group_members, org=slug, graph_project=slug,
                                       group_id=group_id))
    return out


def load_workspaces() -> dict[str, WorkspaceV1]:
    """Return every visible workspace, keyed by workspace id.

    Iterates per-org DBs via :func:`tools.graph.org_ops.list_orgs` and reads
    ``autonomy.workspace#1`` from each, attaching its mount Settings.
    Ops owns DB routing; consumers do not enumerate peers themselves.

    Process-wide cached until a dependent ``setting.changed`` event. A
    single lock protects misses so concurrent callers share one rebuild.
    """
    global _workspaces_cache_value, _workspaces_cache_of, _workspaces_cache_until
    with _cache_lock:
        _ensure_cache_context()
        began = _workspaces_generation
        if (_workspaces_cache_value is None or _workspaces_cache_of != began
                or (_workspaces_cache_until is not None and time.monotonic() >= _workspaces_cache_until)):
            _workspaces_cache_value = None      # a rebuild that fails leaves none
            _workspaces_cache_value, settled = _load_workspaces_uncached()
            _workspaces_cache_of = began
            _workspaces_cache_until = None if settled else time.monotonic() + UNSETTLED_S
        return _workspaces_cache_value


def _load_workspaces_uncached() -> tuple[dict[str, WorkspaceV1], bool]:
    """The workspaces, and whether they can be kept: only for a moment while it can't be
    told how far an organization is trusted. Its own are as their rows say
    then; the last look at a start (machine_reach.require) asks again."""
    refs = org_ops.list_orgs()
    if not refs:
        # Pre-migration / empty-orgs fallback: read scopelessly so a
        # workspace Setting authored in the default DB is still
        # discoverable. ``org=None`` is explicit per auto-cfb8u.
        members = ops.read_set(
            WORKSPACE_SET_ID, org=None, target_revision=WORKSPACE_REVISION_2,
        ).members
        return _compose_workspaces(members, org=None), True
    out, settled = {}, True
    collided = set()
    # A slug is one store: the inventory can list it twice (a legacy
    # orgs/<name>.db beside a relocated local store, both named for it), and
    # reading it twice would count its own workspaces as a collision.
    # An organization only followed offers no workspace.
    for slug in dict.fromkeys(ref.slug for ref in refs if ref.type != "followed"):
        found = _rows_in_org(slug)
        try:
            full, kept = organization_trust.told(slug) if found else (True, True)
        except organization_trust.CantTell:
            logger.warning("how far %s is trusted can't be told just now", slug, exc_info=True)
            full, kept = True, False
        settled = settled and kept
        for wid, workspace in found.items():
            if wid in out:
                collided.add(wid)
            out[wid] = workspace if full else organization_trust.boxed(workspace)
    # An id two organizations define names neither: without the caller's
    # organization, picking one launched another org's workspace (E7).
    for wid in collided:
        del out[wid]
    return out, settled


def get_workspace(workspace_id: str, *, org: str | None = None) -> WorkspaceV1:
    """Look up a single workspace by id, in *org* when the caller knows it.
    Raises :class:`KeyError` if unknown, or if no *org* is given and more
    than one organization defines the id."""
    workspaces = _workspaces_in_org(org) if org is not None else load_workspaces()
    if workspace_id not in workspaces:
        raise KeyError(f"unknown workspace: {workspace_id!r}"
                       + ("" if org is not None else
                          " (or defined in more than one organization: name the organization)"))
    return workspaces[workspace_id]


def load_org_overrides() -> dict[str, OrgOverride]:
    """Return per-slug :class:`OrgOverride` built from ``autonomy.org#1``
    Settings across all org DBs.

    Each org's identity Setting lives in its own DB, keyed by the org slug.
    Fields not present in the Setting payload remain ``None`` so the
    :mod:`tools.dashboard.org_identity` cascade can fall through per-field.

    Process-wide cached until an ``autonomy.org`` changed event.
    """
    global _overrides_cache_value, _overrides_cache_of
    with _cache_lock:
        _ensure_cache_context()
        began = _overrides_generation
        if _overrides_cache_value is None or _overrides_cache_of != began:
            _overrides_cache_value = None       # a rebuild that fails leaves none
            _overrides_cache_value = _load_org_overrides_uncached()
            _overrides_cache_of = began
        return _overrides_cache_value


def _load_org_overrides_uncached() -> dict[str, OrgOverride]:
    refs = org_ops.list_orgs()
    out: dict[str, OrgOverride] = {}
    if not refs:
        # Empty-orgs fallback: read scopelessly so identity Settings
        # authored in the default DB remain discoverable. ``org=None``
        # is explicit per auto-cfb8u.
        members = ops.read_set(ORG_SET_ID, org=None).members
        for m in members:
            out[m.key] = _org_override_from_payload(m.key, m.payload)
        return out
    for ref in refs:
        if cross_org.is_mirror(ref.slug):
            continue
        # ``peers=[]`` — each org publishes its own identity Setting;
        # cross-org merge here would double-register every org's row
        # from every iteration (auto-txg5.4).
        members = ops.read_set(
            ORG_SET_ID, org=ref.slug, peers=[],
        ).members
        for m in members:
            out.setdefault(m.key, _org_override_from_payload(m.key, m.payload))
    # An organization only followed has a say about itself and nobody else, and
    # is found under the name it has here, not the one it sent.
    own = [ref.slug for ref in refs if not cross_org.is_mirror(ref.slug)]
    taken = {_reads_as(name) for slug in own
             for name in (slug, out[slug].name if slug in out else None) if name}
    for ref in refs:
        if cross_org.is_mirror(ref.slug):
            out[ref.slug] = _followed_identity(ref.slug, taken)
    return out


#: How Autonomy's own feed, and the guides that come with the software, look
#: where the feed brought no profile of its own.
_PLATFORM_IDENTITY = {"name": "Autonomy", "color": "#6C63FF",
                      "favicon": "/static/icon-192.png"}


#: Greek and Cyrillic letters that look like Latin ones, lower case.
_LOOKS_LIKE = str.maketrans("авсԁеɡһіјкӏмнорԛгѕтυѵԝхуαβεηικνορτυχωⅼ",
                            "abcdeghijklmhopqrstuvwxyabenikvoptuxwl")


def _reads_as(name: str) -> str:
    """What a glance takes *name* for: other alphabets, accents, digits,
    spaces and signs folded. Only ever compared, never shown."""
    from tools.network.registry.names import skeleton

    plain = _unicodedata.normalize("NFKD", _unicodedata.normalize("NFKC", name).lower())
    return skeleton("".join(ch for ch in plain.translate(_LOOKS_LIKE) if ch.isalnum()))


def _followed_identity(slug: str, taken: set[str]) -> OrgOverride:
    """How a followed organization is shown: by the name and picture it gives
    itself, reduced to plain text and an embedded picture (an address would
    tell its owner who is looking). A name that is already one of ours, or
    Autonomy's without being it, isn't taken over; the short name stands."""
    from tools.graph import from_others

    ours = cross_org.is_platform_mirror(slug)
    sent = next((m.payload for m in ops.read_set(ORG_SET_ID, org=slug, peers=[]).members
                 if isinstance(m.payload, dict)), {})
    look = dict(_PLATFORM_IDENTITY) if ours else {}
    name = from_others.attribute(sent.get("name"), 60)
    glance = _reads_as(name)
    if ours and name or glance and glance not in taken and _reads_as(_PLATFORM_IDENTITY["name"]) not in glance:
        look["name"] = name
    look["byline"] = from_others.attribute(sent.get("byline"), 120)
    if _re.fullmatch(r"#[0-9a-fA-F]{6}", str(sent.get("color") or "")):
        look["color"] = sent["color"]
    icon = str(sent.get("icon_data_uri") or "")
    if _re.fullmatch(r"data:image/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+", icon):
        look["icon_data_uri"] = icon
    return _org_override_from_payload(slug, look)


def _org_override_from_payload(slug: str, payload: dict) -> OrgOverride:
    def _opt(key: str) -> str | None:
        value = payload.get(key)
        if value is None:
            return None
        s = str(value)
        return s if s else None

    return OrgOverride(
        slug=slug,
        name=_opt("name"),
        byline=_opt("byline"),
        color=_opt("color"),
        favicon=_opt("favicon"),
        icon_data_uri=_opt("icon_data_uri"),
    )


# ── Artifact resolution ────────────────────────────────────

