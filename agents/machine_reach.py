"""What a session's container gets of the machine beyond itself.

:func:`reach_of` reads the finished ``docker run`` command, the one that is
started, not a workspace's row. What the launcher gives every session counts
for nothing; with an option nobody has looked at nothing is started
(:class:`UnknownOption`). What a row gives by a name, a key or a folder, is
told by :func:`by_its_rows`, and a mount that the launcher didn't choose
itself (:class:`Ours`) isn't started.

An organization the person trusts fully gets it (agents/organization_trust.py).
For any other, :func:`require` starts nothing that does, asked right before the
command runs, on every way of starting. Nobody is asked anything.
"""

from __future__ import annotations

import functools
import json
import os
import re
from pathlib import Path
from typing import Iterable

from agents import tasks_rest
from agents.env_sources import parse_capability_env_source, parse_workspace_env_source
from agents.organization_trust import is_full, is_its_own

#: All rights on the machine: nested Docker needs them.
ALL_RIGHTS = "all-rights"
#: The machine's own network: whatever listens only on the machine itself.
NETWORK = "network"
#: A folder that holds the installation, the operator's home or Docker's door.
FOLDERS = "folders"
#: Values from the dashboard's own environment: ``variable:<NAME>``.
VARIABLE = "variable:"
#: Another runtime: ``runtime:<name>``.
RUNTIME = "runtime:"
#: Docker's runtime that gives a session a user namespace of its own: its root
#: is a powerless user outside it and it sees no disks, so it gives a session no
#: more rights over the computer than an ordinary one has — nobody is asked
#: about it. (Inside its own box it may do more with the kernel; that is a
#: different question, ab6b7887-e5f §2. Bead auto-y6v2v.)
SYSBOX_RUNTIME = "sysbox-runc"
#: The runtimes that give a session no more rights over the computer than an
#: ordinary one has.
_NO_MORE_THAN_ORDINARY = frozenset({"", "runc", SYSBOX_RUNTIME})
#: One folder or file that this machine's own list gives the workspace: ``folder:<path>``.
FOLDER = "folder:"
#: One entry of the operator's own vault, or of another organization's: ``key:<name>``.
KEY = "key:"
#: What the launcher gives any session, and gives nothing of the machine.
_PLAIN_FLAGS = {"--init", "--rm", "-it", "-i", "-t", "-d"}
_PLAIN_VALUES = {"--name", "-e", "-w", "--add-host", "--entrypoint", "--tmpfs", "--memory", "--memory-swap",
                 "--memory-reservation", "--memory-swappiness", "--pids-limit", "--cpus", "--cgroup-parent", "--label"}

#: What can give something of it, depending on the value.
_ASKED_VALUES = {"--network", "--net", "--runtime", "--mount", "-v", "--volume"}


class Ours(str):
    """The source of a mount that the launcher itself chose. Any other source
    came out of a row."""


#: Whoever holds this door has all rights on the machine.
_DOORS = ["/var/run/docker.sock", "/run/docker.sock"]


def _installation() -> list[str]:
    """The folders no session is given whole, as this process and as Docker name them."""
    from tools.data_paths import DATA_ROOT, HOST_HOME_MOUNT, resolve_orgs_root

    here = Path(__file__).resolve().parent.parent
    named = [here, DATA_ROOT, HOST_HOME_MOUNT, Path.home(), "/var/lib/docker",
             *(os.environ.get(name) for name in ("AUTONOMY_HOST_ROOT", "AUTONOMY_HOST_HOME", "AUTONOMY_HOST_DATA"))]
    try:
        named.append(resolve_orgs_root())
    except Exception:  # noqa: BLE001 - a test without one
        pass
    return [os.path.normpath(str(p)) for p in named if p]


def _holds(folder: str, roots: Iterable[str]) -> bool:
    folder = os.path.normpath(folder)
    return any(root == folder or root.startswith(folder.rstrip("/") + "/") for root in roots)


def _bind_source(option: str, value: str) -> str | None:
    """The machine's folder that a mount option names, None for a volume."""
    if option in ("-v", "--volume"):
        source = value.split(":", 1)[0]
        return source if source.startswith("/") else None
    parts = dict(p.partition("=")[::2] for p in value.split(","))
    if parts.get("type", "volume") != "bind":
        return None
    return parts.get("source") or parts.get("src") or "/"


class NotGiven(RuntimeError):
    """What a row names and no workspace gets in this version, whoever asks."""


def _unused(cap) -> str | None:
    """What of *cap*, an enabled capability, nobody gets: a file of this
    machine, and a folder of the installation that no package of ours names."""
    if getattr(cap, "secret_file_bindings", None):
        return "a file of this computer"
    if any(parse_capability_env_source(v).kind == "file" for v in (getattr(cap, "env_bindings", None) or {}).values()):
        return "a file of this computer"
    named = [getattr(cap, "package_root", None), getattr(getattr(cap, "tool_target", None), "source", None)]
    if any(folder is not None and not _is_a_package(folder) for folder in named):
        return "a folder of this installation"
    return None


def _is_a_package(folder: str) -> bool:
    parts = str(folder).split("/")
    return folder in _shipped() or (parts[:2] == ["agents", "capabilities"] and len(parts) > 2
                                    and all(part not in ("", ".", "..") for part in parts))


@functools.lru_cache(maxsize=1)
def _shipped() -> frozenset[str]:
    """The folders that the packages in this checkout name for themselves."""
    found = set()
    for manifest in (Path(__file__).resolve().parent / "capabilities").glob("*/manifest.json"):
        said = json.loads(manifest.read_text())
        found |= {said.get("package_root"), (said.get("tool_target") or {}).get("source")}
    return frozenset(found - {None})


def a_copys(git_dir: str) -> Ours:
    """*git_dir*, which a session writes into, as the launcher's own choice:
    a managed copy's. The platform's own checkout's only where tasks don't rest."""
    from tools.data_paths import DATA_ROOT

    platforms = Path(__file__).resolve().parent.parent / ".git"
    if Path(git_dir).resolve() == platforms and not tasks_rest.resting():
        return Ours(git_dir)
    if not Path(git_dir).resolve().is_relative_to((DATA_ROOT / "repos").resolve()):
        raise NotGiven(tasks_rest.SENTENCE)
    return Ours(git_dir)


def refuse_the_unused(capabilities) -> None:
    for cap in capabilities or ():
        if (what := _unused(cap)) is not None:
            raise NotGiven(f"not started: the capability {getattr(cap, 'implementation', '?')} names {what}. "
                           "No workspace gets that. A secret belongs in the vault.")


def by_name(org: str | None, env=None, capabilities=(), links=(), folders=()) -> frozenset[str]:
    """What a workspace of *org* gets by a name in its row: an entry of a vault
    that isn't its organization's, a value of the dashboard's own
    environment, a folder out of this machine's own list."""
    sources = [parse_workspace_env_source(v) for v in (env or {}).values() if isinstance(v, str)]
    sources += [parse_capability_env_source(v) for cap in capabilities or () for v in (getattr(cap, "env_bindings", None) or {}).values()]
    keys = [s.locator for s in sources if s.kind == "credential" and s.valid] + [link.key for link in links or ()]
    found = {KEY + key for key in keys if not is_its_own(key, org)}
    found |= {VARIABLE + s.variable for s in sources if s.kind == "host" and s.valid}
    return frozenset(found | {FOLDER + folder for folder in folders})


def by_its_rows(workspace) -> frozenset[str]:
    """:func:`by_name` for *workspace*, a WorkspaceV1 or None."""
    if workspace is None:
        return frozenset()
    from agents.workspace_manager import folders_of_this_machine

    capabilities = getattr(workspace, "capabilities", None) or ()
    refuse_the_unused(capabilities)
    return by_name(workspace.graph_project, getattr(workspace, "env", None), capabilities,
                   getattr(workspace, "vault_links", None) or (), folders_of_this_machine(workspace))


class UnknownOption(RuntimeError):
    """The launcher gave Docker an option that isn't listed here. What it
    gives, and where the next one begins, can't be told: a mistake of ours,
    and no question for the operator. Look at it and list it."""

    def __init__(self, option: str) -> None:
        super().__init__(f"not started: nobody has looked at what the option {option} gives of this machine")


def _options(command: list[str]) -> tuple[list[tuple[str, str]], str]:
    """The options of a ``docker run``, each with its value, and its image;
    :class:`UnknownOption` for one that isn't listed."""
    if command[:2] != ["docker", "run"]:
        raise ValueError("not a docker run")
    found, rest = [], iter(command[2:])
    for word in rest:
        if not word.startswith("-"):
            return found, word                          # what follows is the session's own
        option, joined, value = word.partition("=")
        if word in _PLAIN_FLAGS or option == "--privileged":
            found.append((option, value))
        elif option in _PLAIN_VALUES | _ASKED_VALUES:
            found.append((option, value if joined else next(rest, "")))
        else:
            raise UnknownOption(option)
    raise ValueError("a docker run without an image")


def image_of(command: list[str]) -> str:
    return _options(command)[1]


def reach_of(command: list[str], sources: Iterable[str] = (), host_env_names: Iterable[str] = ()) -> frozenset[str]:
    """What *command*, a ``docker run``, gives of the machine. *sources*: the
    mounts' sources as this process names them, which a volume in the command
    hides. *host_env_names*: variables whose values are the dashboard's own."""
    roots = _installation()
    found = {VARIABLE + name for name in host_env_names}

    def folder(source: str) -> set[str]:
        return ({FOLDERS} if _holds(source, roots) else set()) | ({ALL_RIGHTS} if _holds(source, _DOORS) else set())
    for source in sources:
        found |= folder(str(source))
    for option, value in _options(command)[0]:
        if option == "-e" and "=" not in value:
            found.add(VARIABLE + value)                 # docker takes it from the dashboard's own
            continue
        if option in _PLAIN_FLAGS or option in _PLAIN_VALUES:
            continue
        if option == "--privileged":
            found |= {ALL_RIGHTS} if value != "false" else set()
        elif option in ("--network", "--net"):
            found |= {NETWORK} if value == "host" or value.startswith("container:") else set()
        elif option == "--runtime":
            # Sysbox (and plain runc) give a session no more rights over the
            # computer than an ordinary one has, so nobody is asked about them.
            # Another, unknown runtime might give more, and is asked.
            if value not in _NO_MORE_THAN_ORDINARY:
                found.add(RUNTIME + value)
        elif option in ("--mount", "-v", "--volume"):
            source = _bind_source(option, value)
            found |= folder(source) if source is not None else set()
        else:
            raise UnknownOption(option)
    return frozenset(found)


class NotTrusted(RuntimeError):
    """A start for an organization the person doesn't trust fully, that would
    get something of the machine."""

    #: tools/dashboard/launch_failures.py
    kind = "not-trusted"

    def __init__(self, org: str | None, gets: Iterable[str], name: str = "") -> None:
        #: What the page tells of it.
        self.about = {"workspace": name, "organization": org} if name and org else None
        super().__init__(f"not started: a workspace of {org or 'no organization'} would get {', '.join(sorted(gets))} "
                         "of this computer, and that organization isn't trusted fully here")


def foreseen(workspace) -> frozenset[str]:
    """What a start of *workspace* on this machine gets of it, without
    starting anything: what the launcher makes of its row."""
    from agents.mount_plan import discover_topology
    from agents.session_launcher import REPO_ROOT, docker_runtime_args

    network = ["--network=host"] if workspace.network_host and _on_the_machines_network(discover_topology()) else []
    command = ["docker", "run", *docker_runtime_args(workspace.session_runtime), *network, workspace.image]
    sources = [REPO_ROOT] if getattr(workspace, "host_root_mount_reason", None) else []
    return reach_of(command, sources, workspace.env_from_host or ()) | by_its_rows(workspace)


#: A key's name as people know what it opens, by the first word of its entry.
_KNOWN = {"github": "GitHub", "openrouter": "OpenRouter", "openai": "OpenAI", "anthropic": "Anthropic", "grok": "Grok",
          "jira": "Jira", "gitlab": "GitLab", "slack": "Slack"}


def in_words(workspace) -> str:
    """What sessions of *workspace* can do on this computer beyond their own
    box, in one line of at most three sentences; "" for nothing. Of what a start
    gets, not of what the row's text says."""
    gets = foreseen(workspace)
    said = []
    if ALL_RIGHTS in gets:
        said.append("Can control this computer through Docker.")
    elif FOLDERS in gets:
        said.append("Can change what is installed on this computer.")
    elif any(value.startswith(RUNTIME) for value in gets):
        said.append("Can do more on this computer than other sessions.")
    keys = []
    for value in sorted(gets):
        if value.startswith(KEY):
            entry = value[len(KEY):].rpartition(":")[2]
            keys.append(_KNOWN.get(re.split(r"[._-]", entry)[0].lower()) or f"\u201c{_plain(entry)}\u201d")
        elif value.startswith(VARIABLE):
            keys.append(f"\u201c{_plain(value[len(VARIABLE):])}\u201d")
    if keys:
        keys = list(dict.fromkeys(keys))
        said.append(f"Uses your {_and(keys)} key{'s' * (len(keys) > 1)}.")
    folders = [_plain(os.path.basename(value.rstrip("/"))) or "/" for value in sorted(gets) if value.startswith(FOLDER)]
    if folders:
        said.append(f"Uses the folder{'s' * (len(folders) > 1)} {_and(folders)}.")
    if NETWORK in gets and ALL_RIGHTS not in gets:
        said.append("Shares this computer's network.")
    return " ".join(said[:3])


def _plain(name: str) -> str:
    """A row's own text in a line of ours: only signs one sees, and not many."""
    shown = "".join(c for c in name if c.isprintable())
    return shown if len(shown) <= 40 else shown[:39] + "\u2026"


def _and(names: list[str]) -> str:
    shown = names if len(names) < 4 else [*names[:2], f"{len(names) - 2} more"]
    return " and ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown)


def _on_the_machines_network(topology) -> bool:
    """In a container of its own the dashboard puts every session on its own
    network, whatever a row says (session_launcher.launch_session)."""
    return topology.is_host_process or not topology.network


def require(workspace, command: list[str], mounts: Iterable, *, env=None, capabilities=(), carried: bool = False) -> None:
    """Pass, or :class:`NotTrusted`: asked with the command that is started,
    right before it is. *mounts*: the plan's (mount_plan.MountSpec). One that
    the launcher didn't choose is started only as a folder out of this
    machine's own list, which the person wrote themselves; *env* and
    *capabilities*: the start's own, which count where there is no workspace. *carried*:
    the keys and values came with the start, from the member who starts it, and
    none is opened or read here."""
    mounts = list(mounts)
    refuse_the_unused(capabilities)
    of_the_dashboard = () if carried else getattr(workspace, "env_from_host", None) or ()
    gets = reach_of(command, [m.source for m in mounts], of_the_dashboard)
    named = by_its_rows(workspace) if workspace is not None else by_name(None, env, capabilities)
    gets |= {value for value in named if not (carried and value.startswith(KEY))}
    for mount in mounts:
        if not mount.ours and FOLDER + mount.source not in gets and not {FOLDERS, ALL_RIGHTS} & reach_of(
                ["docker", "run", "image"], [mount.source]):
            raise NotGiven(f"not started: nobody has said where the folder at {mount.dest} comes from")
    gets = {value for value in gets if not value.startswith(FOLDER)}
    org = workspace.graph_project if workspace is not None else None
    if gets and not is_full(org):
        raise NotTrusted(org, gets, getattr(workspace, "name", "") or getattr(workspace, "id", ""))
