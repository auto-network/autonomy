"""Which tmux server holds a session's pane.

New sessions are created on this process's own default server — the node's
``tmux`` sidecar, named by TMUX_TMPDIR (deploy/entrypoint.sh). Panes that
were already running on the HOST's tmux server when a node moved to the
sidecar stay there, visible and drivable, until the operator restarts or
closes them (operator direction 2026-09-26, epic auto-e9mpm). The host server
is reached through the ``/tmp:/host-tmp`` bind; nothing is ever created on it.

``tmux_sessions.tmux_socket`` records the server socket a session lives on:
set at creation, and resolved once by probing for rows that predate it. When
no host server socket exists (every fresh node) there is one server and every
command is plain ``tmux``, exactly as without this module.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess

logger = logging.getLogger(__name__)

#: Where the host's tmux server socket appears in the dashboard container.
LEGACY_HOST_TMPDIR = "/host-tmp"

_cache: dict[str, str] = {}


class PlacementUnknown(RuntimeError):
    """Where a session runs could not be read from its record. A caller
    refuses rather than run a microvm session's call here by accident."""


def _socket_in(tmpdir: str) -> str:
    return os.path.join(tmpdir, f"tmux-{os.getuid()}", "default")


def creation_socket() -> str:
    """The server new sessions are created on: this process's default."""
    return _socket_in(os.environ.get("TMUX_TMPDIR") or "/tmp")


def legacy_socket() -> str | None:
    """The host server's socket, when it exists and is not the default."""
    sock = _socket_in(LEGACY_HOST_TMPDIR)
    if sock == creation_socket() or not os.path.exists(sock):
        return None
    return sock


# tmux reads ``-t name`` as a prefix when no session has that exact name, so a
# command for a closed ``auto-X`` reaches ``auto-X-96`` (auto-rnem8). Every
# ``-t`` that names a session goes through one of these two.


def session_target(name: str) -> str:
    """``-t`` for a command on a session (has-session, kill-session,
    attach-session, set-environment): that name, or nothing. An empty name,
    or one tmux would read as its own id ($0, %0, @0, =x), becomes a bare
    ``=``, which every command refuses."""
    name = str(name)
    return f"={name}" if re.match(r"[A-Za-z0-9_]", name) else "="


def pane_target(name: str) -> str:
    """``-t`` for a command on a session's pane or window (send-keys,
    paste-buffer, capture-pane, set-option, display-message): tmux takes the
    exact form there only with a ``:`` after the name. A bare ``=`` stays as
    it is: ``=:`` is the session tmux used last."""
    target = session_target(name)
    return f"{target}:" if target != "=" and ":" not in target else target


def live_session(name: str) -> bool:
    """Whether the session table holds a session of exactly *name* that has
    not ended. Asked before any tmux command that stops, types into or attaches
    to a session: a name the table does not know reaches no tmux at all
    (auto-rnem8)."""
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state

    try:
        row = dashboard_db.get_session(str(name))
    except Exception:
        logger.warning("tmux_route: session table unreadable for %s", name, exc_info=True)
        return False
    return bool(row) and derive_lifecycle_state(row) not in ("ENDED", "FAILED")


def _session_name(target: str) -> str:
    return str(target).split(":", 1)[0]


def _has_session(sock: str, name: str) -> bool:
    try:
        return subprocess.run(
            ["tmux", "-S", sock, "has-session", "-t", session_target(name)],
            capture_output=True, timeout=5,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def socket_for(target: str) -> str:
    """The socket of the server holding *target*'s session."""
    legacy = legacy_socket()
    if legacy is None:
        return creation_socket()
    name = _session_name(target)
    cached = _cache.get(name)
    if cached:
        return cached
    stored = None
    try:
        from tools.dashboard.dao import dashboard_db
        stored = dashboard_db.get_tmux_socket(name)
    except Exception:
        logger.debug("tmux_route: socket lookup failed for %s", name, exc_info=True)
    if not stored:
        for sock in (creation_socket(), legacy):
            if _has_session(sock, name):
                stored = sock
                break
        if stored:
            record(name, stored)
    if not stored:
        return creation_socket()
    _cache[name] = stored
    return stored


def argv(target: str, *args: str) -> list[str]:
    """``tmux`` argv for a command aimed at *target*'s session."""
    sock = socket_for(target)
    if sock == creation_socket():
        return ["tmux", *args]
    return ["tmux", "-S", sock, *args]


def record(name: str, sock: str) -> None:
    """Remember which server *name* lives on (at creation, or once probed)."""
    _cache[name] = sock
    try:
        from tools.dashboard.dao import dashboard_db
        dashboard_db.set_tmux_socket(name, sock)
    except Exception:
        logger.debug("tmux_route: could not record socket for %s", name, exc_info=True)


def record_created(name: str) -> None:
    record(name, creation_socket())


def list_sessions_result(**kwargs) -> subprocess.CompletedProcess:
    """``tmux list-sessions -F #{session_name}`` across every server.

    A drop-in for the single-server call: with no host server it IS that
    call. Otherwise the two servers' names are merged, and the result fails
    only when neither server answered."""
    cmd = ["tmux", "list-sessions", "-F", "#{session_name}"]
    base = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    legacy = legacy_socket()
    if legacy is None:
        return base
    extra = subprocess.run(
        ["tmux", "-S", legacy, *cmd[1:]], capture_output=True, text=True, **kwargs,
    )
    if extra.returncode != 0:
        return base
    if base.returncode != 0:
        return extra
    names: list[str] = []
    for out in (base.stdout, extra.stdout):
        for line in (out or "").splitlines():
            if line and line not in names:
                names.append(line)
    return subprocess.CompletedProcess(base.args, 0, "\n".join(names) + "\n", base.stderr)


def runtime_host(target: str) -> str | None:
    """The machine_pub of the host whose service runs *target*'s session,
    when it is a microvm session on another machine (graph://11b8d0f1-4b0
    §10.1); None for a container session, an unknown name, or a session this
    machine runs itself. Its runtime routes go there; its record stays here.
    Read from the record every time. Raises :class:`PlacementUnknown` when
    the record cannot be read."""
    name = _session_name(target)
    from tools.dashboard.dao import dashboard_db
    try:
        placement = dashboard_db.get_session_placement(name)
    except Exception as exc:
        logger.warning("tmux_route: placement of %s unreadable", name, exc_info=True)
        raise PlacementUnknown(f"where {name} runs could not be read") from exc
    if not placement or placement["backend"] != dashboard_db.BACKEND_MICROVM:
        return None
    host = placement.get("host_machine_pub")
    if not host or host == _local_machine_pub():
        return None
    return host


#: ``host_connected(machine_pub) -> bool``: whether this dashboard holds a
#: live event stream from that host (``RemoteEvents.connected``), installed
#: by the dashboard when it starts the streams. None where no streams run.
_host_connected = None


#: ``host_unreachable_since(machine_pub) -> float | None``: when that host's
#: stream was lost (``RemoteEvents.unreachable_since``), installed with it.
_host_unreachable_since = None


def set_host_connected(fn, unreachable_since=None) -> None:
    global _host_connected, _host_unreachable_since
    _host_connected = fn
    _host_unreachable_since = unreachable_since


def host_reachability(machine_pub: str) -> tuple[bool | None, float | None]:
    """``(reachable, unreachable since)`` for a microvm host, as this
    dashboard's stream of it says; ``(None, None)`` where no streams run."""
    if _host_connected is None:
        return None, None
    if _host_connected(machine_pub):
        return True, None
    since = _host_unreachable_since(machine_pub) if _host_unreachable_since else None
    return False, since


def deliverable(target: str, *, has_session=None) -> bool:
    """Whether text can be delivered into *target*'s session: a microvm
    session whose host takes it through the forwarded send and is reachable
    now (its event stream is up: an unreachable host is never "delivered",
    §7), or a pane on a tmux server here (*has_session*, default
    ``tmux has-session``). Only a live session of the session table is."""
    host = runtime_host(target)
    if host is not None:
        return live_session(target) and (_host_connected is None or bool(_host_connected(host)))
    if has_session is not None:           # which looks the session up itself
        return bool(has_session(target))
    if not live_session(target):
        return False
    name = _session_name(target)
    return subprocess.run(argv(name, "has-session", "-t", session_target(name)),
                          capture_output=True).returncode == 0


def _local_machine_pub() -> str | None:
    from tools.dashboard import session_presence

    local = session_presence.local_machine()
    return local.machine_pub if local else None
