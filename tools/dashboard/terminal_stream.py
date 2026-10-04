"""A session's terminal over plain HTTP: one attachment per viewer.

The viewer's terminal used to be a WebSocket (``/ws/terminal``), which no
other machine could reach: the peer connection carries requests and streamed
replies, not sockets. So the terminal is two ordinary routes instead
(operator, 2026-10-04: one path for every session, wherever it runs):

* ``GET  /api/terminal/{tmux}/stream`` -- server-sent events. Opening it
  starts one ``tmux attach`` on a pseudo-terminal (an *attachment*); the
  first event names it, every later ``data`` event carries base64 output as
  it is produced; ``exit`` when the attach ends. Closing the stream ends the
  attachment. tmux keeps the session either way.
* ``POST /api/terminal/{tmux}/input`` -- keystrokes and resizes for one
  attachment, by id.

Both are ``@remote``: a session on another machine is the same two calls,
answered there (graph://9642ab99-bae T4 streams the events back). An
organization member's attachment is read-only (``tmux attach -r``, input
refused): a tmux client can open windows outside its session, and on a
shared runner that would be a shell on the runner itself (decision
graph://7b5284be-483).
"""

from __future__ import annotations

import asyncio
import base64
import fcntl
import json
import logging
import os
import pty
import secrets
import signal
import struct
import subprocess
import termios
import threading
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: Seconds between keepalive comments on a quiet stream (proxies close idle
#: responses; the far machine's reply counts activity).
KEEPALIVE_S = 15.0
READ_BYTES = 65536
#: The largest input one POST may carry (a big paste).
MAX_INPUT_BYTES = 256 * 1024
MIN_DIM, MAX_DIM = 2, 1000


@dataclass
class Attachment:
    id: str
    tmux_name: str
    master_fd: int
    proc: subprocess.Popen
    read_only: bool


#: Open attachments on this machine, by id. Ids are 128-bit random: holding
#: one is what lets a POST type into that attachment.
ATTACHMENTS: dict[str, Attachment] = {}


def clamp(value, default: int) -> int:
    try:
        return max(MIN_DIM, min(MAX_DIM, int(value)))
    except (TypeError, ValueError):
        return default


def attach_argv(tmux_name: str, read_only: bool) -> list[str]:
    from tools.dashboard import tmux_route

    args = ["attach-session", "-t", tmux_name] + (["-r"] if read_only else [])
    return tmux_route.argv(tmux_name, *args)


def spawn(argv: list[str], rows: int, cols: int) -> tuple[int, subprocess.Popen]:
    """*argv* on a new pseudo-terminal of *rows* x *cols*: (master fd, process)."""
    master_fd, slave_fd = pty.openpty()
    set_size(master_fd, rows, cols)
    try:
        proc = subprocess.Popen(
            argv, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
            env={**os.environ, "TERM": "xterm-256color"},
            start_new_session=True, close_fds=True,
        )
    finally:
        os.close(slave_fd)
    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    return master_fd, proc


def set_size(master_fd: int, rows: int, cols: int) -> None:
    fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def open_attachment(tmux_name: str, rows: int, cols: int, *, read_only: bool,
                    argv: list[str] | None = None) -> Attachment:
    master_fd, proc = spawn(argv or attach_argv(tmux_name, read_only), rows, cols)
    att = Attachment(secrets.token_hex(16), tmux_name, master_fd, proc, read_only)
    ATTACHMENTS[att.id] = att
    logger.info("terminal: attach %s id=%s read_only=%s", tmux_name, att.id[:8], read_only)
    return att


def resize(att: Attachment, rows: int, cols: int) -> None:
    set_size(att.master_fd, rows, cols)
    try:
        os.kill(att.proc.pid, signal.SIGWINCH)
    except OSError:
        pass


async def write(att: Attachment, data: bytes, *, deadline_s: float = 2.0) -> None:
    """All of *data* into the attachment, in order (the fd is non-blocking)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + deadline_s
    view = memoryview(data)
    while view:
        try:
            written = os.write(att.master_fd, view)
            view = view[written:]
        except BlockingIOError:
            if loop.time() > end:
                raise TimeoutError("terminal input not accepted in time")
            await asyncio.sleep(0.005)


def close(att: Attachment, *, wait: bool = True) -> None:
    """End the attachment (the tmux session itself keeps running). Without
    *wait* it never blocks: the attach process is signalled and reaped by a
    thread, so a cancelled stream can still detach synchronously."""
    if ATTACHMENTS.pop(att.id, None) is None and att.master_fd < 0:
        return
    try:
        att.proc.terminate()
    except Exception:
        pass
    try:
        os.close(att.master_fd)
    except OSError:
        pass
    att.master_fd = -1

    def reap():
        try:
            att.proc.wait(timeout=2)
        except Exception:
            try:
                att.proc.kill()
                att.proc.wait(timeout=2)
            except Exception:
                pass

    if wait:
        reap()
    else:
        threading.Thread(target=reap, name="terminal-reap", daemon=True).start()
    logger.info("terminal: detach %s id=%s", att.tmux_name, att.id[:8])


def _event(name: str, data: str) -> bytes:
    return f"event: {name}\ndata: {data}\n\n".encode()


async def events(att: Attachment):
    """The attachment as server-sent events, until it ends or the reader
    goes away -- either way the attachment is closed."""
    loop = asyncio.get_running_loop()
    output: asyncio.Queue = asyncio.Queue()

    def readable():
        try:
            chunk = os.read(att.master_fd, READ_BYTES)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:
            loop.remove_reader(att.master_fd)
            output.put_nowait(None)
        else:
            output.put_nowait(chunk)

    loop.add_reader(att.master_fd, readable)
    try:
        yield _event("attached", json.dumps({"id": att.id, "read_only": att.read_only}))
        while True:
            try:
                chunk = await asyncio.wait_for(output.get(), KEEPALIVE_S)
            except asyncio.TimeoutError:
                if att.proc.poll() is not None:
                    break
                yield b": keepalive\n\n"
                continue
            if chunk is None:
                break
            yield _event("data", base64.b64encode(chunk).decode("ascii"))
        yield _event("exit", "{}")
    finally:
        # Synchronous: the stream is usually ending because it was cancelled
        # (the reader went away), and under anyio every await here would be
        # cancelled again before it ran.
        try:
            loop.remove_reader(att.master_fd)
        except (ValueError, OSError):
            pass
        close(att, wait=False)
