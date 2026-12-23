"""Uvicorn reload launcher with a zero-downtime worker hand-off.

Stock ``uvicorn --reload`` restarts a worker as terminate → join → spawn, so
every merge costs the full worker startup (15-25 s typical, 181 s observed on
2026-09-07 while ``org_ops.ensure_bootstrap_orgs`` rebuilt catalogs) with the
listening socket accepting into the kernel backlog and nobody answering.

This launcher changes only Uvicorn's ``BaseReload`` seams (``startup``,
``restart``, ``run``, ``shutdown``, plus ``__next__`` to capture what
changed); file watching, socket binding and the worker itself remain
Uvicorn's. The reload becomes:

1. spawn the replacement worker on the same inherited listening socket, with
   the incumbent's PID and a ready-marker path in its environment;
2. keep the incumbent serving until the replacement writes its ready marker
   (it does so at the end of ``_on_startup``, i.e. immediately before Uvicorn
   starts accepting on the shared socket);
3. terminate and join the incumbent, then write the activation marker so the
   replacement runs the steps that require the predecessor to be gone
   (``tools.dashboard.worker_handoff``).

Failure handling keeps the incumbent up: a replacement that exits before
ready, or never reaches ready within the timeout, is logged and discarded
while the old worker keeps serving; further file changes arriving while a
replacement is still starting supersede it (latest code wins, the incumbent
is untouched). A serving worker that dies on its own is respawned with a
backoff instead of leaving the socket orphaned until the next merge.

Before spawning, the incumbent is told over the authenticated
``/api/internal/restart-notice`` route (mode ``handoff``, with the changed
file paths so the worker can attribute the reload to a merge or a direct host
edit) so it snapshots the EventBus replay buffer and the vault key cache for
the replacement to restore at its own startup. The notice is retried for a
bounded time (a busy incumbent's event loop has blocked for 1.9 s) and never
blocks the reload beyond that; a notice that still fails is logged with its
exception and handed to the replacement, which raises a Central attention
item (auto-wb6ok). The incumbent also snapshots the vault when it receives
SIGTERM, so a lost notice no longer loses the vault.

This module is itself watched, so committed probe commits still exercise the
full path; the supervisor process must be restarted once to pick up changes
to this file, because Uvicorn's reloader never re-imports itself.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import signal
import ssl
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib import error, request

from uvicorn._subprocess import get_subprocess
from uvicorn.main import main as uvicorn_main
from uvicorn.supervisors.basereload import HANDLED_SIGNALS, BaseReload

from tools.dashboard import plain_listener, worker_handoff

logger = logging.getLogger("uvicorn.error")

_NOTICE_PATH = "/api/internal/restart-notice"
_TOKEN_HEADER = "X-Dashboard-Restart-Token"
#: Per-attempt timeout and attempts for the hand-off notice. One 1 s attempt
#: lost the vault on 2026-09-27 while the incumbent's loop blocked 0.5-1.9 s
#: (auto-wb6ok). Worst case before spawning: 3 x 10 s + 1 s + 2 s backoff.
_REQUEST_TIMEOUT_SECONDS = 10
_NOTICE_ATTEMPTS = 3
_NOTICE_BACKOFF_SECONDS = (1.0, 2.0)

#: How long a replacement may take to reach ready before it is abandoned and
#: the incumbent kept. Startup has been observed at three minutes; the default
#: is deliberately generous because the incumbent keeps serving throughout.
READY_TIMEOUT_ENV = "DASHBOARD_WORKER_READY_TIMEOUT_SECONDS"
_DEFAULT_READY_TIMEOUT_SECONDS = 900.0
#: Wait for the incumbent's graceful shutdown before escalating to SIGKILL.
_STOP_GRACE_SECONDS = 15.0
#: A serving worker that died is respawned no more often than this.
_RESPAWN_BACKOFF_SECONDS = 10.0

#: How often the reloader looks for changed files where it can't have the
#: kernel tell it. Every 0.3 s, the library's default, took 18 % of a core
#: around the clock on a WSL machine; every 3 s takes about a tenth of that,
#: and a hand-off begins that much later (auto-fmlhd, 2026-12-23).
_LOOK_EVERY_MS = 3000

OUTCOME_READY = "ready"
OUTCOME_DIED = "died"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_SUPERSEDED = "superseded"
OUTCOME_EXIT = "exit"

_handoff_dir: Path | None = None
_original_shutdown = BaseReload.shutdown
_original_next = BaseReload.__next__


def _handoff_directory() -> Path:
    global _handoff_dir
    if _handoff_dir is None:
        _handoff_dir = Path(tempfile.mkdtemp(prefix="dashboard-handoff-"))
    return _handoff_dir


def _ready_timeout_seconds() -> float:
    raw = os.environ.get(READY_TIMEOUT_ENV)
    if not raw:
        return _DEFAULT_READY_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning("ignoring malformed %s=%r", READY_TIMEOUT_ENV, raw)
        return _DEFAULT_READY_TIMEOUT_SECONDS
    return value if value > 0 else _DEFAULT_READY_TIMEOUT_SECONDS


# ── what changed ───────────────────────────────────────────────────────────

def _remember_changes(self: BaseReload, changes) -> None:
    """Stash the changed paths so the pending hand-off can be attributed.
    Best-effort — never let capture affect the reload decision."""
    try:
        if changes:
            self._last_changed_paths = [str(p) for p in changes]
    except Exception:
        pass


def _next_capturing(self: BaseReload):
    """``should_restart`` (via ``__next__``) is the one place the reloader
    knows *what* changed; ``restart()`` does not receive it."""
    try:
        changes = _original_next(self)
    except StopIteration:
        raise
    except Exception as exc:  # noqa: BLE001 — watchfiles has an error type of its own
        # The user's inotify instances are used up. Uvicorn's reloader would
        # end here, and its worker serve the old code for good.
        if getattr(self, "_looks", True):
            raise
        logger.warning("No file watcher for the code (%s): looking for changes every %.0f s",
                       exc, _LOOK_EVERY_MS / 1000)
        _look_for_changes(self)
        return None
    _remember_changes(self, changes)
    return changes


def _look_for_changes(self: BaseReload) -> None:
    """Give a WatchFiles reloader a watcher that looks by itself."""
    from watchfiles import watch

    self._looks = True
    self.watcher = watch(
        *self.reload_dirs, watch_filter=None, stop_event=self.should_exit,
        yield_on_timeout=True, ignore_permission_denied=True,       # as uvicorn's own
        force_polling=True, poll_delay_ms=_LOOK_EVERY_MS)


def _choose_watcher(self: BaseReload) -> None:
    """Before the first look: on WSL, where watchfiles never asks the kernel,
    look at our own pace. Elsewhere uvicorn's watcher stays, until it is
    refused (_next_capturing). Uvicorn's other reloader, without watchfiles,
    has no watcher and stays as it is."""
    if not hasattr(self, "watcher"):
        return
    self._looks = False
    if "microsoft-standard" in platform.uname().release.lower():
        _look_for_changes(self)


# ── incumbent notice ───────────────────────────────────────────────────────

def _restart_notice_url(config: SimpleNamespace) -> str:
    scheme = "https" if getattr(config, "ssl_certfile", None) else "http"
    return f"{scheme}://127.0.0.1:{config.port}{_NOTICE_PATH}"


def _describe_failure(exc: BaseException) -> str:
    """Exception type and message, so a timeout, a refusal and an HTTP
    status read differently in the log."""
    if isinstance(exc, error.HTTPError):
        return f"HTTPError {exc.code}"
    if isinstance(exc, error.URLError):
        return f"URLError: {type(exc.reason).__name__}: {exc.reason}"
    return f"{type(exc).__name__}: {exc}"


def _notify_dashboard(
    config: SimpleNamespace, changed_paths=None, *, mode: str = "handoff",
    sleep=time.sleep,
) -> bool:
    """Ask the incumbent to snapshot hand-off state. Failure never blocks the
    reload beyond the bounded retries.

    ``changed_paths`` (the files uvicorn saw change) is forwarded so the worker
    can attribute the reload to a merge or a direct host edit. Returns True
    once delivered.
    """
    token = os.environ.get("DASHBOARD_RESTART_TOKEN")
    if not token:
        logger.warning("hand-off notice skipped: DASHBOARD_RESTART_TOKEN is unset")
        return False
    body = json.dumps({
        "mode": mode,
        "changed_files": [str(p) for p in (changed_paths or []) if p],
    }).encode("utf-8")
    context = ssl._create_unverified_context() if getattr(config, "ssl_certfile", None) else None
    failure = "no attempt made"
    for attempt in range(1, _NOTICE_ATTEMPTS + 1):
        req = request.Request(
            _restart_notice_url(config),
            data=body,
            headers={_TOKEN_HEADER: token, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=_REQUEST_TIMEOUT_SECONDS, context=context) as response:
                if 200 <= response.status < 300:
                    if attempt > 1:
                        logger.info("hand-off notice delivered on attempt %d", attempt)
                    return True
                failure = f"HTTP {response.status}"
        except (OSError, error.URLError, error.HTTPError) as exc:
            failure = _describe_failure(exc)
        logger.warning("hand-off notice attempt %d/%d failed: %s",
                       attempt, _NOTICE_ATTEMPTS, failure)
        if failure.startswith(("HTTPError 403", "HTTP 403")):
            break  # a wrong token does not improve with retries
        if attempt < _NOTICE_ATTEMPTS:
            sleep(_NOTICE_BACKOFF_SECONDS[min(attempt, len(_NOTICE_BACKOFF_SECONDS)) - 1])
    logger.error("hand-off notice failed (%s); the incumbent's SIGTERM snapshot is "
                 "the remaining vault hand-off", failure)
    return False


# ── process helpers ────────────────────────────────────────────────────────

def _spawn(self: BaseReload, predecessor_pid: int | None):
    """Start a worker with the hand-off environment; returns (process, marker)."""
    marker = _handoff_directory() / f"{uuid.uuid4().hex}.ready"
    previous = {
        key: os.environ.get(key)
        for key in (worker_handoff.READY_MARKER_ENV, worker_handoff.PREDECESSOR_PID_ENV)
    }
    os.environ[worker_handoff.READY_MARKER_ENV] = str(marker)
    if predecessor_pid is not None:
        os.environ[worker_handoff.PREDECESSOR_PID_ENV] = str(predecessor_pid)
    else:
        os.environ.pop(worker_handoff.PREDECESSOR_PID_ENV, None)
    try:
        process = get_subprocess(config=self.config, target=self.target, sockets=self.sockets)
        process.start()
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return process, marker


def _stop(process, *, grace: float = _STOP_GRACE_SECONDS) -> None:
    """Terminate a worker, escalating to SIGKILL if it ignores SIGTERM."""
    if not process.is_alive():
        process.join()
        return
    process.terminate()
    process.join(grace)
    if process.is_alive():
        logger.error("worker [%s] ignored SIGTERM for %.0fs; killing", process.pid, grace)
        process.kill()
        process.join()


def _await_ready(self: BaseReload, child, marker: Path, *, timeout: float) -> str:
    """Block until the replacement is ready, dies, times out, is superseded by
    newer file changes, or the supervisor is asked to exit.

    Change detection reuses ``should_restart`` so the watcher keeps draining;
    it raises ``StopIteration`` when the supervisor's exit event is set.
    """
    deadline = time.monotonic() + timeout
    while True:
        if marker.exists():
            return OUTCOME_READY
        if not child.is_alive():
            return OUTCOME_DIED
        if time.monotonic() >= deadline:
            return OUTCOME_TIMEOUT
        try:
            changes = self.should_restart()
        except StopIteration:
            return OUTCOME_EXIT
        if changes:
            _remember_changes(self, changes)
            logger.warning(
                "%s detected changes in %s while a replacement worker was "
                "still starting; superseding it",
                self.reloader_name, ", ".join(str(c) for c in changes),
            )
            return OUTCOME_SUPERSEDED


# ── BaseReload seams ───────────────────────────────────────────────────────

def _startup_with_handoff(self: BaseReload) -> None:
    logger.info(
        "Started reloader process [%s] using %s (zero-downtime hand-off)",
        self.pid, self.reloader_name,
    )
    for sig in HANDLED_SIGNALS:
        signal.signal(sig, self.signal_handler)
    # The plain-HTTP socket is bound here, once, and inherited by every worker
    # like the TLS socket, so a hand-off never leaves it unanswered.
    plain_listener.attach_to_supervisor(self)
    self.process, self._ready_marker = _spawn(self, None)
    self._last_respawn = time.monotonic()


def _restart_with_handoff(self: BaseReload) -> None:
    old = self.process
    old_marker = getattr(self, "_ready_marker", None)
    incumbent_alive = old.is_alive()
    if incumbent_alive:
        _notify_dashboard(self.config, getattr(self, "_last_changed_paths", None))
    else:
        logger.warning(
            "incumbent worker [%s] is not running; the replacement activates "
            "immediately", old.pid,
        )
    t0 = time.monotonic()
    timeout = _ready_timeout_seconds()
    while True:
        child, marker = _spawn(self, old.pid if incumbent_alive else None)
        logger.info(
            "spawned replacement worker [%s]; incumbent [%s] keeps serving until it is ready",
            child.pid, old.pid,
        )
        outcome = _await_ready(self, child, marker, timeout=timeout)
        if outcome == OUTCOME_SUPERSEDED:
            _stop(child)
            worker_handoff.cleanup_markers(marker)
            continue
        break

    if outcome == OUTCOME_EXIT:
        _stop(child)
        worker_handoff.cleanup_markers(marker)
        return  # shutdown() will stop the incumbent

    if outcome == OUTCOME_DIED:
        logger.error(
            "replacement worker [%s] exited with code %s before becoming ready "
            "after %.1fs; incumbent [%s] keeps serving the previous code",
            child.pid, child.exitcode, time.monotonic() - t0, old.pid,
        )
        child.join()
        worker_handoff.cleanup_markers(marker)
        return

    if outcome == OUTCOME_TIMEOUT:
        logger.error(
            "replacement worker [%s] did not become ready within %.0fs; "
            "stopping it, incumbent [%s] keeps serving the previous code",
            child.pid, timeout, old.pid,
        )
        _stop(child)
        worker_handoff.cleanup_markers(marker)
        return

    ready_after = time.monotonic() - t0
    t1 = time.monotonic()
    _stop(old)
    self.process = child
    self._ready_marker = marker
    self._last_respawn = time.monotonic()
    worker_handoff.signal_activation(marker)
    if old_marker is not None:
        worker_handoff.cleanup_markers(old_marker)
    logger.info(
        "hand-off complete: worker [%s] -> [%s]; replacement ready after %.1fs, "
        "incumbent drained in %.1fs",
        old.pid, child.pid, ready_after, time.monotonic() - t1,
    )


def _respawn_dead_worker(self: BaseReload) -> None:
    now = time.monotonic()
    since = now - getattr(self, "_last_respawn", 0.0)
    if since < _RESPAWN_BACKOFF_SECONDS:
        return
    dead = self.process
    dead.join()
    logger.error(
        "worker [%s] exited unexpectedly with code %s; respawning",
        dead.pid, dead.exitcode,
    )
    old_marker = getattr(self, "_ready_marker", None)
    if old_marker is not None:
        worker_handoff.cleanup_markers(old_marker)
    self.process, self._ready_marker = _spawn(self, None)
    self._last_respawn = now


# ── the TLS pair ───────────────────────────────────────────────────────────

def _tls_pair_signature(config) -> tuple | None:
    """(inode, size, content digest) of the certificate and key the server was
    started with, or None when the server is plain HTTP or a file is missing.
    The content digest is what decides: an mtime is coarse on some
    filesystems and a same-second rewrite must still be seen (the files are a
    few kilobytes, read once per watcher tick)."""
    import hashlib

    paths = [getattr(config, name, None) for name in ("ssl_certfile", "ssl_keyfile")]
    if not paths[0]:
        return None
    signature = []
    for path in paths:
        if not path:
            continue
        try:
            st = os.stat(path)
            with open(path, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            return None
        signature.append((st.st_ino, st.st_size, digest))
    return tuple(signature)


def _tls_pair_changed(self: BaseReload) -> bool:
    """Uvicorn builds the SSL context per worker in Config.load(), so a
    renewed certificate is served by the next hand-off and by nothing else
    (auto-1ei8m): a container restart would drop the warm vault and every
    connection. The renewal script only installs the pair; this notices it."""
    current = _tls_pair_signature(self.config)
    previous = getattr(self, "_tls_pair", None)
    if previous is None or current is None or current == previous:
        self._tls_pair = current
        return False
    # Only a pair that loads is worth a hand-off: a worker spawned on a
    # half-written or mismatched pair would fail its SSL load and die, and
    # the incumbent would serve on. Try again at the next tick instead.
    try:
        ssl.create_default_context().load_cert_chain(
            self.config.ssl_certfile, getattr(self.config, "ssl_keyfile", None) or None)
    except Exception as exc:
        logger.warning("TLS pair changed on disk but does not load yet (%s); waiting", exc)
        return False
    self._tls_pair = current
    return True


def _run_with_handoff(self: BaseReload) -> None:
    self.startup()
    self._tls_pair = _tls_pair_signature(self.config)
    _choose_watcher(self)
    for changes in self:
        if changes:
            logger.warning(
                "%s detected changes in %s. Reloading...",
                self.reloader_name, ", ".join(str(c) for c in changes),
            )
            self.restart()
        elif _tls_pair_changed(self):
            logger.warning(
                "TLS certificate or key changed on disk (%s); handing off to a worker "
                "that loads the new pair", getattr(self.config, "ssl_certfile", ""),
            )
            self._last_changed_paths = [str(getattr(self.config, "ssl_certfile", ""))]
            self.restart()
        elif not self.process.is_alive():
            _respawn_dead_worker(self)
    self.shutdown()


def _shutdown_with_handoff(self: BaseReload) -> None:
    try:
        _original_shutdown(self)
    finally:
        marker = getattr(self, "_ready_marker", None)
        if marker is not None:
            worker_handoff.cleanup_markers(marker)


BaseReload.__next__ = _next_capturing
BaseReload.startup = _startup_with_handoff
BaseReload.restart = _restart_with_handoff
BaseReload.run = _run_with_handoff
BaseReload.shutdown = _shutdown_with_handoff


if __name__ == "__main__":
    uvicorn_main(prog_name="python -m tools.dashboard.reload_with_notice")
