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
from dataclasses import dataclass, field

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
    #: Numbered input: the next batch to apply, and batches that arrived
    #: ahead of it. Lets the browser keep several posts in flight and retry
    #: one whose answer it never saw, while each batch is typed exactly once
    #: and in order.
    next_seq: int = 0
    early: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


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

    args = ["attach-session", "-t", tmux_route.session_target(tmux_name)] + (["-r"] if read_only else [])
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


#: How far ahead of the next expected batch an input may arrive. The browser
#: keeps a handful in flight; anything further is a broken client.
MAX_EARLY = 64


async def write_numbered(att, seq: int, data: bytes, *, write_fn=None) -> str:
    """Batch *seq* of this attachment's input: ``"typed"`` (it went in),
    ``"duplicate"`` (already typed or already held -- a retry), ``"held"``
    (it arrived before an earlier batch and is typed when that one is).
    ``att.next_seq`` afterwards is how far typing has got: every batch below
    it is in. A held batch leaves ``early`` only once its write succeeded,
    and every call tries the held ones again, so a failed write of a held
    batch is retried, never lost (review of 0007).

    "Once" holds for whole writes. A write that times out partway (the pty
    stopped accepting input) raises after some bytes went in, and its retry
    types the batch from the start, so its first part can repeat. Not seen on
    a real pty; not tracked.

    *att* is anything with ``next_seq``, ``early`` and an asyncio ``lock``;
    *write_fn* (``async write_fn(data)``) is how a batch goes in: this
    attachment's pty unless given (the host service's attachment writes to
    the guest's term.attach stream)."""
    put = write_fn or (lambda chunk: write(att, chunk))
    async with att.lock:
        if seq < att.next_seq or seq in att.early:
            outcome = "duplicate"
        elif seq > att.next_seq:
            if seq - att.next_seq > MAX_EARLY:
                raise ValueError("input batch too far ahead")
            att.early[seq] = data
            outcome = "held"
        else:
            await put(data)
            att.next_seq += 1
            outcome = "typed"
        try:
            while att.next_seq in att.early:
                await put(att.early[att.next_seq])
                del att.early[att.next_seq]
                att.next_seq += 1
        except (OSError, TimeoutError):
            logger.warning("terminal: held input for %s not written yet; next call retries",
                           att.id[:8], exc_info=True)
        return outcome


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


async def events(att: Attachment, ended=lambda: False):
    """The attachment as server-sent events, until it ends, the reader goes
    away or *ended* says that the reader is signed in no more -- each way the
    attachment is closed."""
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
        while not ended():
            try:
                chunk = await asyncio.wait_for(output.get(), KEEPALIVE_S)
            except asyncio.TimeoutError:
                if att.proc.poll() is not None:
                    break
                yield b": keepalive\n\n"
                continue
            if chunk is None or ended():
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
