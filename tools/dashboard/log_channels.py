"""Dashboard log channels: one INFO catch-all, buckets for the spammers.

Operator's rule (2026-09-07): "one file is fine as long as nothing is
duplicated; buckets for the spammers". So:

* ``<log dir>/dashboard.log`` — INFO+ from every logger NOT routed below.
  Still the single answer to "what is the dashboard doing".
* routed channels, each its own file, NOT duplicated into ``dashboard.log``:
  ``http`` (one line per request), ``stalls`` (event-loop stall diagnostics),
  ``monitors`` (session / worktree / resource monitors, worktree scans),
  ``fleet`` (fleet sync, enrollment, serving connectors, tools.network.*),
  ``voice`` (dictation websocket + WhisperLive client).
* stdout — WARNING+ from everything, so ``docker logs`` / the launcher's
  ``data/dashboard.log`` capture reads as "what's wrong". Uvicorn's own
  lifecycle lines (``uvicorn.error``) stay on stderr as today and are ALSO
  written to the ``dashboard`` channel so the file has the restart timeline.
* ``connector-<org>.log`` — a link to each serving connector's own log
  (``data/network/serve-*.log``): a separate process, so its lines
  (``fleet.session_control`` requests served, pulls) never pass through
  these channels. Written by link_serving_supervisor at each launch.
* rotation: size-based, ``DASHBOARD_LOG_MAX_BYTES`` × ``DASHBOARD_LOG_BACKUPS``
  per channel (default 50 MB × 5 — days at post-hygiene rates).

The files are written by a thread of its own (:class:`_Writer`), never by the
one that logs: a write waits for the disk, and on the event loop everybody
waited with it (seen 2026-12-24: 32 s, once, while images were being built).
What waits to be written has a limit; beyond it lines are left out, and one
line says how many. WARNING and above also go to stdout at once, so whatever
ends the process leaves its reason there.

Installed programmatically and idempotently (handlers are tagged and replaced
on re-configure) rather than through ``dictConfig``: ``dictConfig`` closes
every existing handler, which under pytest kills the capture handlers of the
test that imported the server, and the server module IS re-imported by the
``test_app`` fixture.

Environment:
``DASHBOARD_LOG_DIR``       where the channel files live (default ``<DATA_ROOT>/logs``)
``DASHBOARD_LOG_CHANNELS``  ``on`` (default) or ``off`` → plain stream logging at
                            INFO, exactly the old ``basicConfig`` behaviour; also
                            the default under ``DASHBOARD_MOCK``.
``DASHBOARD_LOG_STDOUT_LEVEL``  default ``WARNING``
"""

from __future__ import annotations

import copy
import logging
import logging.handlers
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

FORMAT = "%(asctime)s %(name)s %(levelname)s %(message)s"
CATCH_ALL = "dashboard"

#: channel -> logger-name prefixes routed to it (children inherit the route).
CHANNELS: dict[str, tuple[str, ...]] = {
    "http": ("tools.dashboard.server.http",),
    "stalls": ("tools.dashboard.server.stall", "tools.graph.write_lock_stats"),
    "voice": (
        "tools.dashboard.server.voice",
        "tools.dashboard.voice_whisperlive",
        "tools.dashboard.voice_session",
        "tools.dashboard.voice_buffer",
        "tools.dashboard.voice_transcription_settings",
        "tools.dashboard.voiceover",
    ),
    "monitors": (
        "tools.dashboard.session_monitor",
        "tools.dashboard.worktree_monitor",
        "tools.dashboard.resource_monitor",
        "agents.workspace_manager",
    ),
    "fleet": (
        "tools.network",
        "tools.dashboard.link_serving",
        "tools.dashboard.link_serving_supervisor",
        "tools.dashboard.fleet_enrollment_routes",
        "tools.dashboard.fleet_enrollment_service",
        "tools.dashboard.fleet_enrollment_approvals",
    ),
}

_TAG = "_dashboard_log_channel"
_DEFAULT_MAX_BYTES = 50 * 1024 * 1024
_DEFAULT_BACKUPS = 5
#: What may wait to be written: lines, and characters in all of them.
MAX_WAITING, MAX_WAITING_CHARS = 20_000, 8 * 1024 * 1024
#: How long the end of the process waits for the disk.
DRAIN_S = 5.0
#: Uvicorn's last lines. After them it raises the signal that ended it once
#: more, and the process is gone without ``logging.shutdown``: with these,
#: everything that waits is written before it goes on.
_LAST_LINES = ("Application shutdown complete", "Finished server process")

logger = logging.getLogger(__name__)


def channel_for(logger_name: str) -> str:
    """Which channel a logger's records land in."""
    for channel, prefixes in CHANNELS.items():
        for prefix in prefixes:
            if logger_name == prefix or logger_name.startswith(prefix + "."):
                return channel
    return CATCH_ALL


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _level(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip().upper()
    if raw and isinstance(logging.getLevelName(raw), int):
        return logging.getLevelName(raw)
    return default


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    mode = env.get("DASHBOARD_LOG_CHANNELS", "").strip().lower()
    if mode in ("off", "0", "false", "no"):
        return False
    if mode in ("on", "1", "true", "yes"):
        return True
    return not env.get("DASHBOARD_MOCK")


def log_dir(environ=None) -> Path:
    env = os.environ if environ is None else environ
    raw = env.get("DASHBOARD_LOG_DIR")
    if raw:
        return Path(raw)
    from tools.data_paths import DATA_ROOT
    return Path(DATA_ROOT) / "logs"


def _tag(handler: logging.Handler, channel: str) -> logging.Handler:
    setattr(handler, _TAG, channel)
    return handler


def _remove_tagged(target: logging.Logger) -> None:
    for handler in list(target.handlers):
        if getattr(handler, _TAG, None) is not None:
            target.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass


def _say(text: str) -> None:
    """One line to stdout, past the channels."""
    try:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {__name__} WARNING {text}", flush=True)
    except Exception:
        pass


class _NoLock:
    """Only the one thread writes a file; whoever ends the process must not
    wait for it (``logging.shutdown`` takes every handler's lock)."""

    def acquire(self, *_args) -> bool:
        return True

    def release(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        pass


class _File(logging.handlers.RotatingFileHandler):
    """A channel's file. One that can't be written to is said once, until a
    line goes through again."""

    failing = False

    def createLock(self) -> None:
        self.lock = _NoLock()

    def flush(self) -> None:
        if not _writer.stuck():
            super().flush()

    def close(self) -> None:
        if not _writer.stuck():
            super().close()

    def emit(self, record: logging.LogRecord) -> None:
        self._failed = False
        super().emit(record)
        if self.failing and not self._failed:
            self.failing = False
            _say(f"{self.baseFilename} is written to again")

    def handleError(self, record: logging.LogRecord) -> None:
        self._failed = True
        if not self.failing:
            self.failing = True
            _say(f"{self.baseFilename} can't be written to; its lines are lost: {sys.exc_info()[1]}")


class _Writer:
    """The one thread that writes the channels' files, in the order in which
    the lines came."""

    def __init__(self) -> None:
        self._waiting: deque[tuple[logging.Handler, logging.LogRecord, int]] = deque()
        self._chars = 0
        self._writing = False
        self._left_out = 0
        self._written = 0
        #: What had been written when somebody last waited in vain.
        self._stood_at: int | None = None
        self._thread: threading.Thread | None = None
        # Reentrant: a signal handler may log while its own thread is in here.
        self._change = threading.Condition(threading.RLock())

    def put(self, file: logging.Handler, record: logging.LogRecord) -> None:
        size = len(record.msg)
        with self._change:
            if len(self._waiting) >= MAX_WAITING or self._chars + size > MAX_WAITING_CHARS:
                self._left_out += 1
                if self._left_out > 1:
                    return
            else:
                self._waiting.append((file, record, size))
                self._chars += size
                size = -1
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="log-writer")
                self._thread.start()
            self._change.notify_all()
        if size >= 0:
            _say("the disk is too slow for the logs; lines are left out until it has caught up")

    def _run(self) -> None:
        while True:
            with self._change:
                while not self._waiting:
                    self._change.wait()
                file, record, size = self._waiting.popleft()
                self._chars -= size
                self._writing = True
                left_out = 0
                if self._left_out and len(self._waiting) < MAX_WAITING // 2:
                    left_out, self._left_out = self._left_out, 0
            try:
                file.handle(record)
                if left_out:
                    file.handle(logging.LogRecord(__name__, logging.WARNING, __file__, 0, f"{left_out} log lines "
                                                  "(of all files) are missing here: the disk was too slow", None, None))
            except Exception:  # noqa: BLE001 — this thread must not end
                pass
            finally:
                with self._change:
                    self._writing = False
                    self._written += 1
                    self._change.notify_all()

    def stuck(self) -> bool:
        """Whether somebody waited in vain and nothing has been written since.
        Never to the writing thread itself."""
        return self._stood_at == self._written and threading.current_thread() is not self._thread

    def drain(self, seconds: float) -> None:
        """Wait until everything is written. When the disk is stuck: once, not
        for every file, and one line says what is lost with the process."""
        with self._change:
            if self.stuck() or self._change.wait_for(lambda: not self._waiting and not self._writing, seconds):
                return
            self._stood_at, left = self._written, len(self._waiting) + self._writing
        _say(f"the disk doesn't take the logs: {left} lines are not written yet")


_writer = _Writer()


class _Beside(logging.Handler):
    """Hands a channel's lines to :data:`_writer`. ``logging.shutdown``, which
    runs when the process ends, flushes it as any other handler."""

    def __init__(self, file: _File) -> None:
        super().__init__(file.level)
        self.file = file

    def emit(self, record: logging.LogRecord) -> None:
        try:
            # As logging.handlers.QueueHandler.prepare: the text is made now,
            # its arguments may be something else by the time it is written.
            text = self.format(record)
            record = copy.copy(record)
            record.msg = record.message = text
            record.args = record.exc_info = record.exc_text = record.stack_info = None
            _writer.put(self.file, record)
            if record.name == "uvicorn.error" and text.startswith(_LAST_LINES):
                self.flush()
        except Exception:
            self.handleError(record)

    def flush(self) -> None:
        _writer.drain(DRAIN_S)

    def close(self) -> None:
        self.flush()
        self.file.close()
        super().close()


def _file_handler(path: Path, channel: str, max_bytes: int, backups: int,
                  formatter: logging.Formatter) -> logging.Handler:
    file = _File(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
    file.setLevel(logging.INFO)
    file.setFormatter(formatter)
    return _tag(_Beside(file), channel)


class _StdoutHandler(logging.StreamHandler):
    """A stream handler that writes to whatever ``sys.stdout`` is NOW.

    ``logging.StreamHandler(sys.stdout)`` pins the stream object at install
    time; anything that later replaces ``sys.stdout`` (pytest's capture, a
    supervisor re-plumbing the child's fds) would silently keep writing to
    the old one.
    """

    def __init__(self) -> None:
        super().__init__(stream=None)

    @property
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, _value):  # StreamHandler.__init__ assigns; ignore it
        pass


def _stream_handler(level: int, channel: str, formatter: logging.Formatter) -> logging.Handler:
    handler = _StdoutHandler()
    handler.setLevel(level)
    handler.setFormatter(formatter)
    return _tag(handler, channel)


def _routed_loggers() -> list[tuple[str, str]]:
    return [(channel, prefix) for channel, prefixes in CHANNELS.items() for prefix in prefixes]


def describe(directory: Path, stdout_level: int, max_bytes: int, backups: int) -> str:
    parts = [f"{CATCH_ALL}={directory / (CATCH_ALL + '.log')} (INFO catch-all)"]
    parts += [f"{channel}={directory / (channel + '.log')}" for channel in CHANNELS]
    return (
        "log channels: " + " ".join(parts)
        + f"; stdout={logging.getLevelName(stdout_level)}+ (uvicorn.error INFO+)"
        + f"; rotation {max_bytes // (1024 * 1024)}MB x {backups} per channel"
    )


def configure_plain(level: int = logging.INFO) -> None:
    """The pre-channel behaviour: one stream handler on root at INFO."""
    root = logging.getLogger()
    _remove_tagged(root)
    for channel, prefix in _routed_loggers():
        target = logging.getLogger(prefix)
        _remove_tagged(target)
        target.propagate = True
    _remove_tagged(logging.getLogger("uvicorn.error"))
    _remove_tagged(logger)
    root.setLevel(level)
    if not root.handlers:
        root.addHandler(_tag(_stream_handler(level, "plain", logging.Formatter(FORMAT)), "plain"))


def configure(environ=None) -> str | None:
    """Install the channels. Returns the channel-map line, or None when off."""
    env = os.environ if environ is None else environ
    if not enabled(env):
        configure_plain()
        return None
    directory = log_dir(env)
    directory.mkdir(parents=True, exist_ok=True)
    stdout_level = _level("DASHBOARD_LOG_STDOUT_LEVEL", logging.WARNING)
    max_bytes = _env_int("DASHBOARD_LOG_MAX_BYTES", _DEFAULT_MAX_BYTES)
    backups = _env_int("DASHBOARD_LOG_BACKUPS", _DEFAULT_BACKUPS)
    formatter = logging.Formatter(FORMAT)

    root = logging.getLogger()
    _remove_tagged(root)
    root.setLevel(logging.INFO)
    catch_all = _file_handler(directory / f"{CATCH_ALL}.log", CATCH_ALL, max_bytes, backups, formatter)
    root.addHandler(catch_all)
    root.addHandler(_stream_handler(stdout_level, CATCH_ALL, formatter))

    files: dict[str, logging.Handler] = {}
    for channel, prefix in _routed_loggers():
        handler = files.get(channel)
        if handler is None:
            handler = files[channel] = _file_handler(
                directory / f"{channel}.log", channel, max_bytes, backups, formatter,
            )
        target = logging.getLogger(prefix)
        _remove_tagged(target)
        target.propagate = False           # routed: never duplicated into the catch-all
        target.setLevel(logging.NOTSET)
        target.addHandler(handler)
        target.addHandler(_stream_handler(stdout_level, channel, formatter))

    # Uvicorn's lifecycle lines keep their own stderr handler (uvicorn sets
    # propagate=False) and are ALSO written to the catch-all file so the
    # restart timeline is in the same file as the app's own startup phases.
    uv = logging.getLogger("uvicorn.error")
    _remove_tagged(uv)
    uv.addHandler(catch_all)

    # The map line must be discoverable from the stdout capture too, so this
    # module's logger gets one INFO stdout handler of its own.
    _remove_tagged(logger)
    logger.addHandler(_stream_handler(logging.INFO, "map", formatter))
    line = describe(directory, stdout_level, max_bytes, backups)
    logger.info(line)
    return line
