"""Where a shared folder lives on this machine (graph://0fba493b-78d v6,
components 1 and 4), in the node's frame. Everything roots in the volume
contract's ``shared_folders`` store.

    <store>/<org>/<folder_id>/
      current/              the machine's one copy: the read path
      work/<session>/       an empty directory per declaring session; the
                            lease holder's working copy is mounted on it
      commit/<session>/     per declaring session, bound read-write at
                            <path>-commit: the base bundle in, the candidate out
      lowers/<name>/        hard-link copies of current/ that writers' overlay
                            working copies use as their lower layer; inside
                            the folder root so they share current/'s filesystem

The machine copy is changed ONLY by creating a new file and renaming it into
place, or by unlinking (graph://0fba493b-78d v6, component 1): a file in
``current/`` is never written, truncated, chmod-ed or touched in place, so a
hard link to it taken earlier keeps the old bytes.
"""

from __future__ import annotations

from pathlib import Path

from tools.graph.schemas.shared_folder import valid_folder_id


def store_root() -> Path:
    from tools.data_paths import resolve_store
    return resolve_store("shared_folders")


def folder_root(org: str, folder_id: str, *, root: Path | None = None) -> Path:
    if not org or "/" in org or org.startswith("."):
        raise ValueError(f"not an organization slug: {org!r}")
    if not valid_folder_id(folder_id):
        raise ValueError(f"not a folder id: {folder_id!r}")
    return (root if root is not None else store_root()) / org / folder_id


def read_path(org: str, folder_id: str, *, root: Path | None = None) -> Path:
    return folder_root(org, folder_id, root=root) / "current"


def session_work_path(org: str, folder_id: str, session_name: str, *,
                      root: Path | None = None) -> Path:
    if not session_name or "/" in session_name or session_name.startswith("."):
        raise ValueError(f"not a session name: {session_name!r}")
    return folder_root(org, folder_id, root=root) / "work" / session_name


def session_commit_path(org: str, folder_id: str, session_name: str, *,
                        root: Path | None = None) -> Path:
    """The session's commit directory: the host puts the base bundle here at
    a lease grant, and the session writes its candidate delta here
    (graph://0fba493b-78d v19 component 3). A plain read-write bind."""
    if not session_name or "/" in session_name or session_name.startswith("."):
        raise ValueError(f"not a session name: {session_name!r}")
    return folder_root(org, folder_id, root=root) / "commit" / session_name


def commit_container_path(container_path: str) -> str:
    """Where the session sees its commit directory: beside the read path."""
    return container_path.rstrip("/") + "-commit"


def working_container_path(container_path: str) -> str:
    """Where the lease holder's writable working copy appears in a session:
    beside the read path, derived from the same mount row."""
    return container_path.rstrip("/") + "-work"


def lower_path(org: str, folder_id: str, name: str, *, root: Path | None = None) -> Path:
    """Where a hard-link lower of the machine copy goes: same filesystem."""
    if not name or "/" in name or name.startswith("."):
        raise ValueError(f"not a lower name: {name!r}")
    return folder_root(org, folder_id, root=root) / "lowers" / name


def empty_placeholder(*, root: Path | None = None) -> Path:
    """One empty directory bound read-only where a DISABLED folder's read
    path would be: a session still launches (v13), and this machine never
    has a ``current/`` for a folder it does not keep -- an existing copy
    directory is what the lease's acquire reads as "has a copy"."""
    return (root if root is not None else store_root()) / ".empty"
