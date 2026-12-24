"""What a session's container gets of the machine beyond itself, and whether
the operator has said yes to it (graph: bead auto-y6v2v).

:func:`reach_of` reads the finished ``docker run`` command, the one that is
started, not a workspace's row. What the launcher gives every session counts
for nothing; with an option nobody has looked at nothing is started
(:class:`UnknownOption`). What a row gives by a name, a key or a folder, is
asked for by that name (:func:`by_its_rows`), and a mount that the launcher
didn't choose itself (:class:`Ours`) isn't started. :func:`require` is
asked with it right before the command runs, on every way of starting.

The yes is for a workspace as it is: another image name, build recipe or start
script decides anew what runs with these rights, and asks again
(:func:`mark`). Nothing else of its row does.

It is a row of ``autonomy.machine.workspace-reach`` in this machine's own
store, which only the dashboard's own code writes, on the operator's tap
(tools/dashboard/workspace_reach_central.py). It names what the workspace may
have: less passes, more asks again.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from agents import tasks_rest
from agents.env_sources import parse_capability_env_source, parse_workspace_env_source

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
#: What an organization's mail password is sent to: ``mailbox:<vault entry>@<host>:<port>``,
#: said yes to under the name :data:`MAILBOX`, which no workspace has.
MAIL_SERVER = "mailbox:"
MAILBOX = "@mailbox"

_FORM = re.compile(r"all-rights|network|folders|variable:[A-Za-z_][A-Za-z0-9_]*|runtime:[A-Za-z0-9_.-]+"
                   # A path or a name is the row's own text: shown, so bounded and in one line.
                   r"|folder:/[^\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]{0,500}|key:[A-Za-z0-9_.:/@ -]{1,200}"
                   r"|mailbox:[A-Za-z0-9_.-]{1,200}@[a-z0-9.-]{1,253}:[0-9]{1,5}")

#: What the launcher gives any session, and gives nothing of the machine.
_PLAIN_FLAGS = {"--init", "--rm", "-it", "-i", "-t", "-d"}
_PLAIN_VALUES = {"--name", "-e", "-w", "--add-host", "--entrypoint", "--tmpfs", "--memory", "--memory-swap",
                 "--memory-reservation", "--memory-swappiness", "--pids-limit", "--cpus", "--cgroup-parent", "--label"}

#: What can give something of it, depending on the value.
_ASKED_VALUES = {"--network", "--net", "--runtime", "--mount", "-v", "--volume"}


def is_reach(value: object) -> bool:
    return isinstance(value, str) and _FORM.fullmatch(value) is not None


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


def _is_its_own(key: str, org: str | None) -> bool:
    if org == "personal":
        return ":" not in key
    return bool(org) and key.startswith(f"{org}:")


def by_name(org: str | None, env=None, capabilities=(), links=(), folders=()) -> frozenset[str]:
    """What a workspace of *org* gets by a name in its row: an entry of a vault
    that isn't its organization's, a value of the dashboard's own
    environment, a folder out of this machine's own list."""
    sources = [parse_workspace_env_source(v) for v in (env or {}).values() if isinstance(v, str)]
    sources += [parse_capability_env_source(v) for cap in capabilities or () for v in (getattr(cap, "env_bindings", None) or {}).values()]
    keys = [s.locator for s in sources if s.kind == "credential" and s.valid] + [link.key for link in links or ()]
    found = {KEY + key for key in keys if not _is_its_own(key, org)}
    found |= {VARIABLE + s.variable for s in sources if s.kind == "host" and s.valid}
    return _shown(found | {FOLDER + folder for folder in folders})


def _shown(found: Iterable[str]) -> frozenset[str]:
    """*found*, when each of it can stand in a request."""
    for value in found:
        if not is_reach(value):
            raise NotGiven(f"not started: {value[:200]!r} can't be shown as it is, so nobody can be asked about it")
    return frozenset(found)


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
    return _shown(found)


@dataclass(frozen=True)
class Asker:
    """The workspace a start is for."""

    org: str
    workspace: str
    #: The recipe its image is built from, "" for one that is taken as it is.
    recipe: str = ""


def asker(workspace) -> Asker:
    """*workspace* (workspace_settings.WorkspaceV1) as the one a start is for."""
    from agents import workspace_settings

    recipe = workspace_settings.resolve_provision(workspace.id, org=workspace.graph_project).get("dockerfile") or ""
    return Asker(org=workspace.graph_project, workspace=workspace.id, recipe=recipe)


def mark(image: str, recipe: str, start_script: str) -> str:
    """What decides what runs in a container: a sum of each, "-" for none."""
    return ":".join(hashlib.sha256(part.encode()).hexdigest() if part else "-" for part in (image, recipe, start_script))


def covers(allowed: object, runs: str) -> bool:
    """Whether a yes to *allowed* is one to *runs*. A task starts without the
    workspace's start script: that is less, not another thing."""
    if not isinstance(allowed, str) or allowed.count(":") != 2:
        return False
    (image, recipe, script), (now_image, now_recipe, now_script) = allowed.split(":"), runs.split(":")
    return (image, recipe) == (now_image, now_recipe) and now_script in (script, "-")


class NeedsTheOperator(RuntimeError):
    """A start that waits for the operator's yes. *asked*: all this workspace gets."""

    #: tools/dashboard/launch_failures.py
    kind = "needs-the-operator"

    def __init__(self, asker: Asker | None, asked: frozenset[str], runs: str, workspace=None) -> None:
        name = f"workspace {asker.workspace!r} of {asker.org}" if asker else "a session of no workspace"
        super().__init__(f"{name} gets {', '.join(sorted(asked))} on this machine, and the operator hasn't said yes to that")
        self.asker, self.asked, self.runs, self.workspace = asker, asked, runs, workspace
        #: What the page tells of it; whoever opens the request adds its id.
        self.about = {"reach": "full" if ALL_RIGHTS in asked else "some"}


def foreseen(workspace) -> tuple[frozenset[str], str]:
    """What a start of *workspace* on this machine would get of it, and its
    :func:`mark`, without starting anything: what the launcher makes of its row.
    A start asks anew, of the command itself; this is for asking beforehand."""
    from agents import workspace_settings
    from agents.mount_plan import discover_topology
    from agents.session_launcher import REPO_ROOT, docker_runtime_args

    provision = workspace_settings.resolve_provision(workspace.id, org=workspace.graph_project)
    network = ["--network=host"] if workspace.network_host and _on_the_machines_network(discover_topology()) else []
    command = ["docker", "run", *docker_runtime_args(workspace.session_runtime), *network, workspace.image]
    sources = [REPO_ROOT] if getattr(workspace, "host_root_mount_reason", None) else []
    return (reach_of(command, sources, workspace.env_from_host or ()) | by_its_rows(workspace),
            mark(workspace.image, provision.get("dockerfile") or "", provision.get("startup_script") or ""))


def _on_the_machines_network(topology) -> bool:
    """In a container of its own the dashboard puts every session on its own
    network, whatever a row says (session_launcher.launch_session)."""
    return topology.is_host_process or not topology.network


def stands(workspace) -> bool | None:
    """Whether *workspace* could start here now: True, None when nobody has
    said yes to it as it is, False after a no."""
    try:
        asked, runs = foreseen(workspace)
    except NotGiven:
        return True                                     # nothing to say yes to: the start itself says why it can't
    if not asked:
        return True
    return answered(said(workspace.graph_project, workspace.id), asked, runs)


def answered(answer: dict | None, asked: Iterable[str], runs: str) -> bool | None:
    """What *answer* says to *asked* for a workspace that is *runs*: yes, no, or nothing."""
    if answer is None or not covers(answer.get("runs"), runs) or not set(asked) <= set(answer.get("asked") or ()):
        return None
    return set(asked) <= set(answer.get("may") or ())


def said(org: str, workspace: str) -> dict | None:
    """The operator's answer for *workspace* on this machine: ``{may, runs, ...}``, or None."""
    from tools.graph import settings_ops
    from tools.graph.schemas.workspace_reach import SET_ID, row_key

    row = settings_ops.read_set_member(SET_ID, row_key(org, workspace), org="machine")
    payload = getattr(row, "payload", None)
    return payload if isinstance(payload, dict) else None


def mailbox_may(org: str, servers: Iterable[str]) -> bool:
    """Whether the operator has said yes, on this machine, to every one of
    *servers* (:data:`MAIL_SERVER`) for *org*'s mail. Asked right before the
    password leaves, with what it is about to be sent to."""
    servers = set(servers)
    return bool(servers) and answered(said(org, MAILBOX), servers, mark("", "", "")) is True


def require(workspace, command: list[str], mounts: Iterable, start_script: str = "", *, env=None, capabilities=(),
            carried: bool = False) -> None:
    """Pass, or :class:`NeedsTheOperator`: asked with the command that is
    started, right before it is. A start that names no workspace has no yes,
    and neither has one whose answer can't be read. *mounts*: the plan's
    (mount_plan.MountSpec). One that the launcher didn't choose is started
    only as a folder out of this machine's own list; *env* and
    *capabilities*: the start's own, which count where there is no workspace. *carried*:
    the keys came with the start, from the member who starts it, and none is
    opened here."""
    mounts = list(mounts)
    refuse_the_unused(capabilities)
    asked = reach_of(command, [m.source for m in mounts], getattr(workspace, "env_from_host", None) or ())
    named = by_its_rows(workspace) if workspace is not None else by_name(None, env, capabilities)
    asked |= {value for value in named if not (carried and value.startswith(KEY))}
    for mount in mounts:
        if not mount.ours and FOLDER + mount.source not in asked and not {FOLDERS, ALL_RIGHTS} & reach_of(
                ["docker", "run", "image"], [mount.source]):
            raise NotGiven(f"not started: nobody has said where the folder at {mount.dest} comes from")
    if not asked:
        return
    who = asker(workspace) if workspace is not None else None
    runs = mark(image_of(command), who.recipe if who else "", start_script)
    answer = said(who.org, who.workspace) if who else None
    if not answered(answer, asked, runs):
        raise NeedsTheOperator(who, asked, runs, workspace)
