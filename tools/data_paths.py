"""Shared safety controls for resolving operator data directories.

Production keeps its historical repository-local defaults. Tests and other
isolated callers can set ``AUTONOMY_REFUSE_REAL_DATA_FALLBACK=1`` to require an
explicit root; an omitted isolation variable then fails loudly at resolution
time instead of touching the operator's live ``data/`` tree.

**The volume contract (auto-lr6gu).** :data:`STORE_MANIFEST` is the
authoritative enumeration of every persistent store a running node owns:
its location inside the volume and the environment variable that roots
it. It is the single source for three things that must never drift
apart — the resolvers below, the completeness regression test, and
DEPLOY.md's volume table. Adding a store means adding a manifest row; a
store absent from the manifest is not in the contract.

Two rooting failures the manifest exists to prevent, both found by the
B1 audit and both invisible to ``test_no_hardcoded_host_paths.py``
(which looks for host-ABSOLUTE paths):

- *coincidence rooting* — a store resolved repo-relative with no
  environment override lands in the volume only because the checkout
  happens to sit at ``/app`` with the volume at ``/app/data``. It is not
  contract-rooted, and it moves silently if that layout changes.
- *split resolvers* — the same store resolved in two places, only one of
  which honours the environment variable. Rooting the deployment then
  moves one reader and not the other: a split brain rather than an error.
"""

from __future__ import annotations

import os
import stat
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

REFUSE_REAL_DATA_FALLBACK_ENV = "AUTONOMY_REFUSE_REAL_DATA_FALLBACK"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

#: The repository checkout and its ``data/`` directory — the historical
#: default root, and the volume mount point inside the node image.
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_ROOT = REPO_ROOT / "data"


class RealDataFallbackRefused(RuntimeError):
    """An isolated caller attempted to use a repository-local data default."""


@dataclass(frozen=True)
class Store:
    """One persistent store in the node's volume contract."""

    key: str
    relative: str  # location inside the volume root
    env: Optional[str]  # the variable that roots it
    kind: str  # "db" | "dir" | "file"
    description: str  # rendered into DEPLOY.md's volume table
    #: Derived rooting: this store has no variable of its own and instead
    #: roots BESIDE the named anchor store, moving wherever the anchor's
    #: variable moves it. Still contract-rooted — one knob, two stores —
    #: never coincidence rooting.
    roots_with: Optional[str] = None
    #: A secret kept as a plaintext file ON PURPOSE, and why: it is needed
    #: before the operator signs in -- sign-in is what warms the vault after
    #: a reboot (operator ruling 2026-10-01, auto-es7ja: "keep the files on
    #: disc that need to be accessible before login and move the rest into
    #: the vault"). Every other node-generated secret is a vault row or a
    #: ramfs file re-minted at start, and is not a store here.
    pre_sign_in: Optional[str] = None
    #: Why no copy of a node carries it, in a few words: mostly, whoever finds
    #: the copy could sign in with it. A restored node starts without it.
    kept_out: Optional[str] = None
    #: What the person does again after a restore because of that.
    again: Optional[str] = None

    def default(self, root: Optional[Path] = None) -> Path:
        base = Path(root) if root is not None else DEFAULT_DATA_ROOT
        return base / self.relative


#: Every store a running node reads or writes, in DEPLOY.md's render order.
STORE_MANIFEST: tuple = (
    Store("orgs", "orgs", "AUTONOMY_ORGS_DIR", "dir",
          "per-org graph DBs — identity Settings and credential rows "
          "(**the secret store**; organizations only)"),
    # The two local stores deliberately have NO environment variable of
    # their own: they root beside the orgs directory, wherever that
    # resolves, so the ONE knob (`AUTONOMY_ORGS_DIR` / the ambient root)
    # moves all three identity-bearing stores together. A second variable
    # would be a second resolver for the same data — the split-brain this
    # manifest exists to prevent — and anything that pins every store env
    # per-process (the hermetic test harness) would silently share one
    # personal store across isolation boundaries.
    Store("personal", "personal.db", None, "db",
          "the operator's own store — follows them across their fleet; "
          "not an organization, lives beside `orgs/` and roots with it",
          roots_with="orgs"),
    Store("machine", "machine.db", None, "db",
          "this machine's own store — never leaves this computer; "
          "not an organization, lives beside `orgs/` and roots with it",
          roots_with="orgs"),
    Store("dashboard", "dashboard.db", "DASHBOARD_DB", "db",
          "dashboard operational store"),
    Store("auth", "auth.db", "AUTH_DB", "db",
          "dashboard auth store"),
    Store("dispatch", "dispatch.db", "DISPATCH_DB", "db",
          "dispatch operational store"),
    Store("approval_requests", "approval_requests.db", "APPROVAL_REQUESTS_DB", "db",
          "approval-request store"),
    Store("web_push", "web-push.db", "WEB_PUSH_DB", "db",
          "Web Push subscriptions and bounded transport outbox (never inbox truth)",
          kept_out="tied to this computer's address",
          again="Switch notifications on again on each device."),
    Store("commit_workflow", "commit_workflow.db", "COMMIT_WORKFLOW_DB", "db",
          "commit-workflow store"),
    Store("mission_control", "mission_control.db", "MISSION_CONTROL_DB", "db",
          "Mission Control store (missions + site revisions)"),
    Store("mcp_relay", "mcp_relay.db", "MCP_RELAY_DB", "db",
          "MCP-relay peer store (per-openai-session org bindings + crosstalk grants)",
          kept_out="open access of connected ChatGPT chats",
          again="Connect ChatGPT again."),
    Store("identity_sessions", "dashboard_identity_sessions.db",
          "DASHBOARD_IDENTITY_SESSION_DB", "db",
          "identity unlock-session store",
          kept_out="open sign-ins",
          again="Sign in once on each device."),
    Store("dashboard_session_secret", "dashboard-session.secret", None, "file",
          "mode-0600 Dashboard session-token and local access-result destination key; "
          "moves with the identity-session realm",
          roots_with="identity_sessions",
          pre_sign_in="HMAC-signs the sign-in cookie itself (unlock_routes._session_secret)",
          kept_out="signs the sign-in cookie",
          again="Sign in once on each device."),
    Store("pending_joins", "pending_joins.db", "AUTONOMY_PENDING_JOINS_DB", "db",
          "restart-safe invite-join progress (identifiers and counts only)"),
    Store("serving_keys", "network", "AUTONOMY_NETWORK_KEY_DIR", "dir",
          "the serving connectors' working files (certificate, log, control "
          "descriptor, lock); holds no key material since 2026-09-20, the "
          "serving keys are machine-vault rows (graph://67d0aa5f-885 D4)"),
    Store("web_push_keys", "web-push-keys", "WEB_PUSH_KEY_DIR", "dir",
          "mode-0700 VAPID keyring for Dashboard Web Push (mode-0600 key files)",
          pre_sign_in="the push worker signs pending-approval pushes from dashboard "
                      "start, before sign-in; every subscription is pinned to the key",
          kept_out="signs the notifications",
          again="Switch notifications on again on each device."),
    Store("tls_cert", "tls.crt", "AUTONOMY_TLS_CERT", "file",
          "TLS certificate (self-signed by default)",
          kept_out="goes with its key",
          again="Accept the new certificate once in each browser."),
    Store("tls_key", "tls.key", "AUTONOMY_TLS_KEY", "file",
          "TLS private key",
          pre_sign_in="uvicorn serves the unlock page over HTTPS with it",
          kept_out="the dashboard's private TLS key",
          again="Accept the new certificate once in each browser."),
    # The shared tracker and each org's (`orgs/<slug>/`): credentials.env (the
    # per-org Dolt SQL user and password), config.yaml, metadata.json. The Dolt
    # data lives in the dolt container's own volume, not here. BEADS_DIR is the
    # variable every node reader already honours for this directory.
    Store("beads", ".beads", "BEADS_DIR", "dir",
          "beads tracker config — per-org Dolt SQL credentials (mode-0600 "
          "`credentials.env`), `config.yaml`, `metadata.json`; backed up as "
          "config files only, never Dolt data",
          pre_sign_in="the dispatcher's bd polls Dolt from boot and the hourly "
                      "host backup dumps beads, both while the vault is cold"),
    Store("agent_runs", "agent-runs", "DASHBOARD_AGENT_RUNS_DIR", "dir",
          "session artifacts"),
    Store("session_traces", "session-traces", "DASHBOARD_TRACE_DIR", "dir",
          "session traces"),
    Store("dropbox", "dropbox", "AUTONOMY_DROPBOX_DIR", "dir",
          "machine-global operator dropbox objects and receipt metadata"),
    Store("browser_profiles", "browser-profiles", "BROWSER_PROFILES_DIR", "dir",
          "persistent browser profiles by organization and workspace "
          "(`<org>/<workspace>/<name>`) — site sign-in state; not backed up",
          kept_out="cookies of signed-in websites",
          again="Sign in again to the websites your assistants use."),
    Store("kept_work", "kept-work", "AUTONOMY_KEPT_WORK_DIR", "dir",
          "files nobody had added to git, kept for 30 days when a session's worktree is removed "
          "(`<session>/<repo>-<time>.tar.gz`, mode 0600); may hold secrets, so not backed up",
          kept_out="what sessions never saved, often secrets, for 30 days only"),
    Store("shared_folders", "shared-folders", "AUTONOMY_SHARED_FOLDERS_DIR", "dir",
          "organization-shared folders: this machine's one copy of each kept folder (`<org>/<folder-id>/current`, the read path), its retained manifests, cached deltas and per-session working directories"),
)

#: A person's own files that lie beside the stores above and in none of them yet
#: (auto-hu3w9 makes them stores): the personal store's attachments, pictures
#: pasted to sessions, (``uploads/fleet``) attachments that came from another of
#: the operator's computers, and the pictures of designs and presentations. An
#: organization's attachments lie in ``orgs/`` with its store.
ATTACHED_FILE_DIRS: tuple = ("attachments", "uploads", "experiments")
#: The designs and presentations themselves (agents/design_db.py).
ATTACHED_DBS: tuple = ("experiments.db",)

STORES_BY_KEY = {store.key: store for store in STORE_MANIFEST}

#: The operator's local stores, derived from the manifest (the rows with
#: derived rooting beside the orgs store). THE single source for these
#: names: tools.graph.db and tools.network.ledger both consume it, so the
#: two resolvers cannot disagree about which slugs are not organizations
#: (the split-resolver failure this module exists to prevent).
LOCAL_STORE_KEYS = tuple(
    store.key for store in STORE_MANIFEST if store.roots_with == "orgs"
)


class LocalStoreUnreadableError(RuntimeError):
    """A file at a local store's legacy path cannot be read at all.

    "There is no data" and "I cannot read this" are different states, and
    merging them makes a damaged store indistinguishable from an empty one
    — every downstream decision then treats damage as absence, and absence
    is the benign case, so the merge fails toward accepting (and here,
    MOVING) the broken thing. A corrupt file is never classified, never
    served, and never migrated; the operator inspects or restores it."""


#: Tri-state legacy-file classification. The three states are distinct on
#: purpose (see LocalStoreUnreadableError): a readable database with no
#: orgs row or no orgs table is the legitimate unclaimed shape (the
#: on-demand machine store); only an actual read failure is "unreadable".
LOCAL_STORE_SHARED_ORG = "shared-org"
LOCAL_STORE_UNCLAIMED = "local-or-unclaimed"
LOCAL_STORE_UNREADABLE = "unreadable"


def _bootstrap_org_classification(path: Path) -> str:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT type FROM orgs LIMIT 1").fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return LOCAL_STORE_UNCLAIMED
            return LOCAL_STORE_UNREADABLE
        finally:
            conn.close()
    except sqlite3.Error:
        return LOCAL_STORE_UNREADABLE
    if row is None:
        return LOCAL_STORE_UNCLAIMED
    return LOCAL_STORE_SHARED_ORG if row[0] == "shared" else LOCAL_STORE_UNCLAIMED


#: Per-process memo of legacy-file classification. A hit only ever refers to
#: a file still at its legacy path; the operator remedy moves the file away,
#: after which the exists() check short-circuits before this is consulted.
#: A cached "shared" or "unreadable" verdict after an in-place repair
#: over-refuses until restart — the correct direction to be wrong.
_LEGACY_STORE_CLASSIFICATION: dict = {}


def classify_legacy_local_store(legacy: Path) -> str:
    key = str(legacy)
    cached = _LEGACY_STORE_CLASSIFICATION.get(key)
    if cached is None:
        cached = _bootstrap_org_classification(legacy)
        _LEGACY_STORE_CLASSIFICATION[key] = cached
    return cached


def resolve_local_store_path(name: str, orgs_dir: Path) -> Path:
    """THE resolver for a local store's file, given the resolved orgs dir.

    One function, every consumer — tools.graph.db and the ledger's
    org_ledger_db_path both call it, so the classification (shared-org
    routing, unreadable refusal) cannot be enforced on one side and absent
    on the other. Deriving a NAME from the manifest prevents drift in the
    name; only sharing the LOGIC prevents drift in behavior, and two
    copies that agree on the normal cases agree exactly where agreement is
    worthless.

    ``data/<name>.db`` beside the orgs directory; a file still at the
    legacy ``orgs/<name>.db`` keeps resolving THERE until relocation, but
    only when it is genuinely unclaimed: a shared organization stranded
    under a reserved name is never served as a local store (the real,
    possibly not-yet-created home is answered instead), and an unreadable
    file refuses loudly rather than being adopted."""
    target = orgs_dir.parent / f"{name}.db"
    if target.exists():
        return target
    legacy = orgs_dir / f"{name}.db"
    if legacy.exists():
        classification = classify_legacy_local_store(legacy)
        if classification == LOCAL_STORE_UNCLAIMED:
            return legacy
        if classification == LOCAL_STORE_UNREADABLE:
            if not legacy.exists():
                # The file vanished between the exists() check and the
                # probe — a lost race with a concurrent relocator, which is
                # ABSENCE, not damage; the distinction is the filesystem's
                # to make, not the error message's. Drop the memoized
                # verdict: it described a file that no longer exists, and a
                # rollout-window writer may legitimately recreate the path.
                _LEGACY_STORE_CLASSIFICATION.pop(str(legacy), None)
                return target
            raise LocalStoreUnreadableError(
                f"{legacy} cannot be read; refusing to classify it, serve "
                f"it as the {name!r} store, or migrate it. Inspect or "
                f"restore the file, then restart."
            )
    return target


class AmbiguousDataRoot(RuntimeError):
    """``AUTONOMY_DATA_ROOT`` was set to something that cannot be an
    unambiguous base directory. Fail closed rather than guess."""


DATA_ROOT_ENV = "AUTONOMY_DATA_ROOT"


def resolve_data_root() -> Optional[Path]:
    """The ambient BASE directory for the whole volume (auto-fm4zz).

    A base DIRECTORY, never a whole-DB pin: it composes with each store's
    ``relative`` (and with the org slug via ``base/orgs/<org>.db``), so it
    has no org-discarding failure mode — the property that killed the
    retired ``GRAPH_DB``-as-root idea (see resolve_caller_db_path's
    conflict refusal, auto-23d9m). Precedence everywhere: the store's own
    variable → this base → the explicit ``root`` argument → the
    repository default under the refuse guard.

    Relative values are refused fail-closed: an ambient root that changes
    meaning with the working directory is an ambiguity, and the seam
    ruling (23d9m/fm4zz) says ambiguity refuses rather than resolves.
    """
    value = os.environ.get(DATA_ROOT_ENV)
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise AmbiguousDataRoot(
            f"{DATA_ROOT_ENV}={value!r} is not an absolute path; an ambient "
            f"base that depends on the working directory is ambiguous"
        )
    return path


#: The single effective volume base directory, imported everywhere in place
#: of a per-module repo-local ``data/`` join (auto-dnjn0). It is the ambient
#: :data:`AUTONOMY_DATA_ROOT` when that is set, else the historical
#: repository-local :data:`DEFAULT_DATA_ROOT` — so with the variable unset
#: (the case today) ``DATA_ROOT == DEFAULT_DATA_ROOT`` and no default moves.
#: Composing with :func:`resolve_data_root` keeps one env-reading path and
#: inherits its fail-closed refusal of an ambiguous relative root, rather than
#: introducing a second, laxer reader of the same variable.
DATA_ROOT = resolve_data_root() or DEFAULT_DATA_ROOT


#: The operator's home directory, mounted read-only in the dashboard and the
#: host terminal on a Compose node (docker-compose.yml; graph://89d3c8df-544
#: §3). Credential import and transcript ingest read the operator's files
#: here; nothing is written.
HOST_HOME_MOUNT = Path("/host-home")


def local_session_path(stored: str) -> str:
    """Re-root a stored session-transcript path into THIS process's data frame.

    A container-session transcript always lives under ``<data>/agent-runs/…``.
    Ingest has historically stored that path in whatever frame observed it —
    ``/data/…`` (a container), ``/home/jeremy/…/data/…`` (the host cron),
    ``/app/data/…`` — so a path stored in one frame does not resolve in
    another. Re-rooting by the stable ``/agent-runs/`` anchor onto the local
    :data:`DATA_ROOT` makes any of those forms resolve to the real file here,
    with no dependence on which frame wrote it. Paths without the anchor
    (host ``.claude`` transcripts, mounted at their own absolute path in every
    frame) pass through unchanged.
    """
    anchor = "/agent-runs/"
    i = stored.find(anchor)
    if i == -1:
        return stored
    return str(DATA_ROOT).rstrip("/") + stored[i:]


def write_in_run_dir(run_dir: str | Path, rel: str, data: bytes | str, *, new: bool = False, mode: int = 0o644) -> Path:
    """Write *data* as *rel* in a session's run directory; its path.

    The session writes there too, links included. So no link is followed on
    the way, whatever changes meanwhile: each folder is opened inside the one
    before, and the file is made afresh in the last. What went by its name is
    replaced, or with *new* :class:`FileExistsError`. A folder that is a link
    is refused (``OSError``)."""
    *folders, name = Path(rel).parts
    if Path(rel).is_absolute() or ".." in (*folders, name):
        raise ValueError(f"{rel!r} is not a place in a run directory")
    os.makedirs(run_dir, exist_ok=True)
    at = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for folder in folders:
            try:
                os.mkdir(folder, dir_fd=at)
            except FileExistsError:
                pass
            try:
                inner = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=at)
            except OSError as exc:
                raise PermissionError(f"{folder} in {run_dir} is no folder of its own") from exc
            os.close(at)
            at = inner
        if not new:
            try:
                os.unlink(name, dir_fd=at)
            except FileNotFoundError:
                pass
        with open(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=at), "wb") as f:
            f.write(data.encode() if isinstance(data, str) else data)
            os.fchmod(f.fileno(), mode)
    finally:
        os.close(at)
    return Path(run_dir) / rel


def _run_dir_of(path: str | Path, run_dir: str | Path | None = None) -> tuple[str, tuple[str, ...]] | None:
    """The run directory that *path* is in, links to it followed, and the way
    from there: *run_dir*, else ``…/agent-runs/<run>`` or one of the store of
    that name. None for a path in none."""
    path = Path(path)
    if run_dir is not None and path.is_relative_to(run_dir):
        return os.path.realpath(run_dir), path.relative_to(run_dir).parts
    parts = path.parts
    if "agent-runs" in parts[:-1]:
        end = parts.index("agent-runs") + 2
    else:
        try:
            store = resolve_store("agent_runs")
        except RealDataFallbackRefused:
            return None                         # a test that has no such store
        if not path.is_relative_to(store) or path == store:
            return None
        end = len(store.parts) + 1
    return os.path.realpath(os.path.join(*parts[:end])), parts[end:]


def leads_out_of_run_dir(path: str | Path, run_dir: str | Path | None = None) -> bool:
    """Whether *path* names something in a session's run directory and a link
    on the way there leads elsewhere, inside it too. The way to the run
    directory is ours, and may be a link. For what is given to Docker, which
    follows them."""
    found = _run_dir_of(path, run_dir)
    return found is not None and (".." in found[1] or os.path.realpath(path) != os.path.join(found[0], *found[1]).rstrip("/"))


def open_session_file(path: str | Path, mode: str = "r", **kwargs):
    """Open a file of a session for reading: a transcript, or what lies beside it.

    A session writes in its own run directory, links too. What was opened has
    to be a file in that directory, wherever the name led and whatever changed
    on the way: it is asked of the open file. Otherwise
    :class:`PermissionError`. A file in no run directory isn't a session's to
    change and opens as usual."""
    found = _run_dir_of(path)
    if found is None:
        return open(path, mode, **kwargs)
    f = open(path, mode, opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK), **kwargs)      # a pipe doesn't wait
    try:
        opened = f"/proc/self/fd/{f.fileno()}"
        real = os.readlink(opened) if os.path.islink(opened) else os.path.realpath(path)
        if not real.startswith(found[0] + os.sep) or not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise PermissionError(f"{path} is no file of its run directory")
    except BaseException:
        f.close()
        raise
    return f


def is_session_file(path: str | Path) -> bool:
    """Whether :func:`open_session_file` opens *path*."""
    try:
        open_session_file(path, "rb").close()
    except OSError:
        return False
    return True


def read_session_file(path: str | Path, *, encoding: str | None = None, errors: str | None = None) -> str:
    """The text of a file of a session (:func:`open_session_file`)."""
    with open_session_file(path, encoding=encoding, errors=errors) as f:
        return f.read()


def refuse_real_data_fallback_enabled() -> bool:
    """Return whether repository-local fallback paths must be refused."""
    value = os.environ.get(REFUSE_REAL_DATA_FALLBACK_ENV, "")
    return value.strip().lower() in _TRUE_VALUES


def _refuse(what: str, env: Optional[str]) -> RealDataFallbackRefused:
    hint = f"set {env}" if env else "pass an explicit root"
    return RealDataFallbackRefused(
        f"refusing repository data fallback for {what}: {hint} "
        f"(or unset {REFUSE_REAL_DATA_FALLBACK_ENV})"
    )


def resolve_store(key: str, *, root: Path | str | None = None) -> Path:
    """Resolve one manifest store to an absolute path.

    Precedence: the store's environment variable → *root* (the volume
    root this caller is operating on) → the repository-local default.
    Under the refuse guard that last step raises instead of silently
    touching the operator's live tree.

    The environment variable deliberately outranks *root*: a writer that
    is handed a volume root and a reader that only knows the environment
    must agree on one path, or the writer lays state down where the
    reader will not look. :func:`resolve_orgs_root` follows the same
    order, so there is one precedence rule across every store.

    Every reader of a store MUST resolve through here, so that rooting a
    deployment moves all of its readers together (no split resolvers).
    """
    try:
        store = STORES_BY_KEY[key]
    except KeyError:
        raise KeyError(f"{key!r} is not in the volume contract manifest") from None
    if store.roots_with:
        # Derived rooting: beside the ANCHOR store, wherever the anchor's
        # own resolution puts it (its env variable, the ambient base, the
        # caller's volume root, or the default — in that order). The same
        # rule tools.graph.db applies for the local stores, stated once in
        # the contract so a rooted deployment moves anchor and dependent
        # together.
        anchor = resolve_store(store.roots_with, root=root)
        return anchor.parent / store.relative
    if store.env:
        env_value = os.environ.get(store.env)
        if env_value:
            return Path(env_value)
    ambient = resolve_data_root()
    if ambient is not None:
        # The ambient base outranks the *root* argument for the same
        # writer/reader-convergence reason the store variable outranks
        # both: a reader that only knows the environment must agree with
        # a writer that was handed a root.
        return store.default(ambient)
    if root is not None:
        return store.default(root)
    if refuse_real_data_fallback_enabled():
        raise _refuse(store.relative, store.env)
    return store.default()


def resolve_orgs_root(
    root: Path | str | None,
    *,
    default: Path,
) -> Path:
    """Resolve the organization DB root — the identity and secret store.

    Same precedence as every other store (:func:`resolve_store`):
    ``AUTONOMY_ORGS_DIR`` → *root* (the deployment root a caller is
    operating on) → the repository-local default. The variable outranks
    *root* so a writer handed a deployment root and a reader that knows
    only the variable converge on one path; for the orgs store that
    disagreement would put identity and credential rows where readers do
    not look, which is the worst version of the bug.

    An operator naming this directory EXPLICITLY (a ``--orgs-dir`` flag)
    should not be overridden by the environment — those call sites use
    their flag directly and reach here only when it is absent.

    The refuse-fallback guard is unchanged: an unrooted resolution still
    raises rather than touching the operator's live tree.
    """
    env = os.environ.get("AUTONOMY_ORGS_DIR")
    if env:
        return Path(env)
    ambient = resolve_data_root()
    if ambient is not None:
        return ambient / "orgs"
    if root is not None:
        return Path(root)
    if refuse_real_data_fallback_enabled():
        raise _refuse("data/orgs", "AUTONOMY_ORGS_DIR")
    return default


def org_beads_dir(org: str | None):
    """The org's provisioned bead-tracker dir, or None (shared tracker).

    Per-org bead databases (autonomy@74585ba): an org whose config dir
    exists under ``DATA_ROOT/.beads/orgs/<slug>/`` routes bd to its own
    database on the shared Dolt server. Everyone else — autonomy
    included — uses the shared dir and database ``auto``.
    """
    if org:
        candidate = DATA_ROOT / ".beads" / "orgs" / str(org)
        if (candidate / "metadata.json").is_file():
            return candidate
    return None


#: What a tracker's credentials.env may say to bd; nothing else in it counts.
_BEADS_CLIENT_ENV = frozenset({"BEADS_DOLT_SERVER_USER", "BEADS_DOLT_PASSWORD",
                               "BEADS_DOLT_SERVER_HOST", "BEADS_DOLT_SERVER_PORT"})


def beads_client_env(beads_dir=None) -> dict:
    """Client env additions for one bd invocation against *beads_dir*.

    Reads the dir's ``credentials.env`` (BEADS_DOLT_SERVER_USER /
    BEADS_DOLT_PASSWORD — the per-org SQL user, operator ruling
    2026-08-24: no shared root). Returns {} when the dir has no
    credentials file, letting bd's defaults apply.
    """
    d = beads_dir if beads_dir is not None else DATA_ROOT / ".beads"
    out: dict = {}
    try:
        for line in (d / "credentials.env").read_text().splitlines():
            line = line.strip()
            k, _, v = line.partition("=")
            if k.strip() in _BEADS_CLIENT_ENV:
                out[k.strip()] = v.strip()
    except OSError:
        pass
    if beads_dir is not None:
        out["BEADS_DIR"] = str(beads_dir)
    return out


#: Files whose frames are the open itself, not its caller.
_OPENER_FILES = ("data_paths.py", "db.py", "store.py")


def note_org_file_created(path: Path | str, existed: bool) -> None:
    """Log an open that CREATED a file in the organizations directory.

    A forgotten organization came back as an empty store and no log line
    named what made it (auto-2rqvu, Home 2026-11-21 21:24:55Z). GraphDB and
    LedgerStore both create a missing file on open; each now reports a file
    it created under the orgs root, with the process and the calling frame,
    so the next such creation names itself. Evidence, not a fix: the
    creating-open hazard itself is auto-4vl0i."""
    if existed:
        return
    p = Path(path)
    try:
        orgs = resolve_orgs_root(None, default=DATA_ROOT / "orgs").resolve()
        if p.resolve().parent != orgs or not p.exists():
            return
    except OSError:
        return
    import logging
    import traceback

    caller = next((f for f in reversed(traceback.extract_stack()[:-1])
                   if Path(f.filename).name not in _OPENER_FILES), None)
    where = f"{caller.filename}:{caller.lineno} in {caller.name}" if caller else "unknown"
    logging.getLogger(__name__).warning("created %s pid=%d from %s", p, os.getpid(), where)
