"""Sign a harness in from the dashboard, inside Autonomy (operator, 2026-12-03).

A new node often has no Claude, Codex or Grok sign-in on the computer, and
asking the person to install a CLI on their own machine is the wrong answer:
the session image already ships all three. This runner starts the harness's
own login in a throwaway container of that image and relays what the person
needs (a link, a device code, or a box to paste Claude's code into) to the
onboarding screen; the provider's sign-in happens in the person's browser.

Private terminal on purpose, never the tmux sidecar: ``claude setup-token``
prints the long-lived token to its screen, and tmux panes are mirrored to the
session viewer (on every machine) and kept in scrollback. Here the output is
read by this process only and never logged; the token goes from the CLI to
:func:`credential_import.run_import` and so into the vault. The container
(``--rm``, tmpfs home, no volumes) and the scratch home are gone afterwards.

Flows (verified against the CLIs in the session image, 2026-12-03):

* claude ``setup-token``: prints ``https://claude.ai/oauth/authorize?…`` and
  waits for the code the person pastes; prints the year-long ``sk-ant-oat…``
  token. No short-lived login is involved.
* codex ``login --device-auth``: prints ``https://auth.openai.com/codex/device``
  and a one-time code; writes ``~/.codex/auth.json`` once approved.
* grok ``login --device-auth``: prints ``https://accounts.x.ai/oauth2/device?
  user_code=…`` and the code; writes ``~/.grok/auth.json``.

On a new computer the session image is still being made (about ten minutes,
from the source and from a release). A sign-in begun meanwhile is ``preparing``:
it waits for the image as a session does (image_build_worker.look), goes on by
itself while somebody looks at its page, and fails only when the build did.

One runner serves every purpose: onboarding, renewing a token (the import
replaces the token on the same account), and depositing an organization's
shared account (``org=``).
"""

from __future__ import annotations

import base64
import logging
import fcntl
import os
import pty
import re
import secrets
import select
import shutil
import signal
import struct
import tempfile
import termios
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger(__name__)

#: The image every session runs from; it carries claude, codex and grok.
IMAGE = "autonomy-session"
LABEL = "autonomy.signin=1"
#: How long a sign-in may wait for the person (Codex's code lives 15 min).
TIMEOUT_S = 15 * 60
#: How long the CLI may take to show its sign-in link before the sign-in is
#: reported as failed, with its output, instead of a spinner that never ends.
START_TIMEOUT_S = 60
#: Pause between a pasted code and its Enter (see Runner.paste).
PASTE_ENTER_DELAY_S = 0.4
#: A wide terminal keeps the sign-in URL on one line.
COLUMNS, ROWS = 400, 50
MAX_OPEN = 8
#: How often a sign-in that waits for the image looks again.
LOOK_AGAIN_S = 2
#: Its page asks every second, a page in the background every minute. The
#: sign-in itself begins only while one does: its link runs out.
SEEN_S = 75
#: One that nobody has asked for this long is given up.
FORGOTTEN_S = 60 * 60

_AUTH_BEGIN, _AUTH_END = "@@AUTONOMY-AUTH-BEGIN@@", "@@AUTONOMY-AUTH-END@@"
_HOME = "/tmp/signin-home"


def _dump(path: str) -> str:
    """Shell that prints *path* base64-framed after a successful login."""
    return (f"printf '\\n{_AUTH_BEGIN}\\n'; base64 -w0 \"$HOME/{path}\"; "
            f"printf '\\n{_AUTH_END}\\n'")


COMMANDS = {
    "claude": "claude setup-token",
    "codex": f"codex login --device-auth && {_dump('.codex/auth.json')}",
    "grok": f"grok login --device-auth && {_dump('.grok/auth.json')}",
}
#: Where the import looks for each harness's result in a home directory.
RESULT_FILES = {"claude": ".claude/.setup-token", "codex": ".codex/auth.json",
                "grok": ".grok/auth.json"}

_ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<>=]*[A-Za-z~]|\x1b[()][A-Z0-9]|\r")
_OSC8 = re.compile(r"\x1b\]8;[^;]*;(https://[^\x07\x1b]+)(?:\x07|\x1b\\)")
_URLS = {
    "claude": re.compile(r"https://claude\.ai/oauth/authorize\?\S+"),
    "codex": re.compile(r"https://auth\.openai\.com/\S*device\S*"),
    "grok": re.compile(r"https://accounts\.x\.ai/\S*device\S*"),
}
_CODE = re.compile(r"\b([A-Z0-9]{4}-[A-Z0-9]{4,5})\b")
_CLAUDE_TOKEN = re.compile(r"sk-ant-oat\d\d-[A-Za-z0-9_\-]{40,}")
_PASTE_PROMPT = re.compile(r"paste\s*code", re.I)


def plain(raw: str) -> str:
    """Terminal output as text: escape sequences dropped."""
    return _ANSI.sub("", raw)


def parse(harness: str, raw: str) -> dict:
    """What the screen shows so far: ``{link, code, needs_paste, token,
    auth_json}`` (absent keys are None). Pure: tested on the CLIs' real
    output."""
    text = plain(raw)
    link = None
    for match in _OSC8.finditer(raw):
        if _URLS[harness].match(match.group(1)):
            link = match.group(1)
    if link is None:
        found = _URLS[harness].search(text)
        link = found.group(0) if found else None
    out = {"link": link, "code": None, "needs_paste": False, "token": None, "auth_json": None}
    if harness == "claude":
        out["needs_paste"] = bool(link) and bool(_PASTE_PROMPT.search(text))
        token = _CLAUDE_TOKEN.search(text)
        out["token"] = token.group(0) if token else None
    else:
        code = _CODE.search(text.split(link, 1)[1] if link and link in text else text)
        out["code"] = code.group(1) if code else None
        if _AUTH_BEGIN in text and _AUTH_END in text:
            blob = text.split(_AUTH_BEGIN, 1)[1].split(_AUTH_END, 1)[0]
            try:
                out["auth_json"] = base64.b64decode("".join(blob.split())).decode("utf-8")
            except Exception:
                out["auth_json"] = None
    return out


def docker_argv(harness: str, image: str = IMAGE, name: str | None = None) -> list[str]:
    return [
        "docker", "run", "--pull=never", "--rm", "-i", "-t", "--name", name or f"autonomy-signin-{secrets.token_hex(4)}",
        "--label", LABEL,  # deploy/remove.sh finds it by this, whatever its image is called by then
        "--tmpfs", f"{_HOME}:rw,mode=1777", "-e", f"HOME={_HOME}", "-e", "TERM=xterm",
        "-e", f"COLUMNS={COLUMNS}", "--entrypoint", "sh", image, "-c", COMMANDS[harness],
    ]


@dataclass
class SignIn:
    id: str
    harness: str
    org: str | None
    purpose: str
    started_at: float
    state: str = "starting"          # preparing | starting | link | waiting | connected | expired | failed | cancelled
    link: str | None = None
    code: str | None = None
    needs_paste: bool = False
    account: str | None = None
    detail: str | None = None
    reason: str | None = None        # why it failed, in words for people
    renews: tuple[str, str | None] | None = None   # the one account it is for: (id, the person's name for it)
    became: str | None = None        # the account it was saved as
    seen_at: float = 0.0             # when its page last asked
    _pid: int | None = None
    _fd: int | None = None
    _container: str | None = None
    _raw: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def view(self) -> dict:
        return {"id": self.id, "harness": self.harness, "state": self.state, "link": self.link,
                "code": self.code, "needs_paste": self.needs_paste, "account": self.account,
                "detail": self.detail, "reason": self.reason, "purpose": self.purpose,
                "renews": self.renews and {"account_id": self.renews[0], "name": self.renews[1]},
                "same": self.same()}

    def same(self) -> bool | None:
        """Whether the account that was to be renewed is the one signed in to;
        None where that isn't known: not finished, or the provider didn't
        say whose sign-in one of the two is."""
        from tools.graph.credential_import import UNKNOWN_ACCOUNT

        if self.renews is None or self.became is None:
            return None
        if self.renews[0] == self.became:
            return True
        unknown = any(one.startswith(UNKNOWN_ACCOUNT) for one in (self.renews[0], self.became))
        return None if unknown else False


def _image_ready(*, begins: bool = False) -> bool:
    """Whether the image is there; False while it is being made. Raises
    LaunchFailure, in words for people, when it isn't and won't be."""
    from tools.dashboard import image_build_worker

    return image_build_worker.look(IMAGE, "personal", begins=begins)


def _spawn(argv: list[str]) -> tuple[int, int]:
    """Start *argv* on a fresh pseudo-terminal; answers (pid, master fd).

    subprocess.Popen, never pty.fork(): the dashboard is a heavily threaded
    free-threaded CPython, and a bare fork() there can leave the child stuck
    before exec on a lock another thread held (the macOS run, 2026-12-04: no
    `docker run` ever appeared and the screen sat on "Opening Claude's
    sign-in…"). Popen's launcher is built for threaded parents."""
    import subprocess

    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
    try:
        proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave,
                                start_new_session=True, close_fds=True)
    finally:
        os.close(slave)
    return proc.pid, master


def _seal(harness: str, org: str | None, *, token: str | None, auth_json: str | None):
    """Write the result into a scratch home and run the existing import on it
    (the same path a sign-in found on the computer takes); the scratch home is
    removed whatever happens."""
    from tools.graph import credential_import

    scratch = tempfile.mkdtemp(prefix="autonomy-signin-")
    try:
        path = os.path.join(scratch, RESULT_FILES[harness])
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token if harness == "claude" else (auth_json or ""))
        report = credential_import.run_import(scratch, harnesses={harness}, org=org)
        return report.results[0] if report.results else None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


_OVER = ("connected", "failed", "expired", "cancelled")


class Runner:
    """The open sign-ins of this process. Injected spawn/seal for tests."""

    def __init__(self, *, spawn: Callable = _spawn, seal: Callable = _seal,
                 now: Callable[[], float] = time.time, image: str = IMAGE,
                 remove: Callable[[str], None] | None = None,
                 image_ready: Callable[..., bool] = _image_ready) -> None:
        self._spawn, self._seal, self._now, self._image = spawn, seal, now, image
        self._remove = remove or self._docker_rm
        self._image_ready = image_ready
        self._open: dict[str, SignIn] = {}
        self._lock = threading.Lock()

    def start(self, harness: str, *, org: str | None = None, purpose: str = "onboarding",
              renews: tuple[str, str | None] | None = None) -> SignIn:
        if harness not in COMMANDS:
            raise ValueError("harness must be claude, codex or grok")
        with self._lock:
            for key in [k for k, s in self._open.items() if s.state in _OVER]:
                self._open.pop(key, None)
            for waiting in self._open.values():
                if waiting.state == "preparing" and (waiting.harness, waiting.org, waiting.purpose, waiting.renews) == (harness, org, purpose, renews):
                    waiting.seen_at = self._now()
                    return waiting
            if len(self._open) >= MAX_OPEN:
                raise RuntimeError("too many sign-ins in progress")
            signin = SignIn(id=secrets.token_urlsafe(12), harness=harness, org=org, purpose=purpose, renews=renews,
                            started_at=self._now(), seen_at=self._now(), state="preparing")
            self._open[signin.id] = signin
        if self._looks_ready(signin, begins=True):
            self._begin(signin)
        elif signin.state == "preparing":
            logger.info("harness sign-in %s (%s) waits for the session image", signin.id[:6], harness)
            threading.Thread(target=self._wait_for_image, args=(signin,), daemon=True,
                             name=f"harness-signin-waits-{harness}").start()
        return signin

    def _looks_ready(self, signin: SignIn, *, begins: bool = False) -> bool:
        from tools.dashboard.launch_failures import LaunchFailure

        try:
            return self._image_ready(begins=begins)
        except LaunchFailure as failed:
            with signin._lock:
                if signin.state == "preparing":
                    # What follows its first sentence is about starting a session.
                    signin.state, signin.reason = "failed", str(failed).split(". ")[0].rstrip(".") + "."
            return False
        except Exception:  # noqa: BLE001 — no answer is no reason to end it, nor to wait for good
            logger.warning("the session image could not be looked at for a sign-in; it is looked at again",
                           exc_info=True)
            return False

    def _wait_for_image(self, signin: SignIn) -> None:
        while signin.state == "preparing":
            time.sleep(LOOK_AGAIN_S)
            unseen = self._now() - signin.seen_at
            if unseen > FORGOTTEN_S:
                self.cancel(signin.id)
            elif self._looks_ready(signin) and unseen <= SEEN_S:
                self._begin(signin)

    def _begin(self, signin: SignIn) -> None:
        with signin._lock:
            if signin.state != "preparing":
                return  # taken back meanwhile
            signin.state, signin.started_at = "starting", self._now()
            signin._container = f"autonomy-signin-{secrets.token_hex(6)}"
            try:
                signin._pid, signin._fd = self._spawn(docker_argv(signin.harness, self._image, signin._container))
            except OSError as exc:
                signin.state, signin.detail = "failed", f"The sign-in could not start: {type(exc).__name__}"
                logger.warning("harness sign-in %s could not start", signin.id[:6], exc_info=True)
                return
        logger.info("harness sign-in %s started: %s pid=%s container=%s",
                    signin.id[:6], signin.harness, signin._pid, signin._container)
        threading.Thread(target=self._read, args=(signin,), daemon=True,
                         name=f"harness-signin-{signin.harness}").start()

    def get(self, signin_id: str) -> SignIn | None:
        signin = self._open.get(signin_id)
        if signin is not None:
            signin.seen_at = self._now()
        return signin

    def current(self, renews: str | None = None) -> SignIn | None:
        """The sign-in that is under way, for a page opened again: the set-up's,
        or the one that renews the account *renews*."""
        under_way = [s for s in list(self._open.values()) if s.state not in _OVER and (
            s.purpose == "onboarding" if renews is None else s.renews is not None and s.renews[0] == renews)]
        return self.get(under_way[-1].id) if under_way else None

    def paste(self, signin_id: str, code: str) -> SignIn:
        signin = self._open.get(signin_id)
        if signin is None or not signin.needs_paste or signin.state != "link":
            raise LookupError("no sign-in is waiting for a code")
        code = (code or "").strip()
        if not code or len(code) > 512 or any(c in code for c in "\r\n\x1b"):
            raise ValueError("that code is not valid")
        # The code, then Enter as its own keystroke: Claude Code's Ink input
        # treats one fast write as a paste, and a "\r" inside a paste is text,
        # not a submit (macOS run, 2026-12-04: stuck after the paste).
        os.write(signin._fd, code.encode("utf-8"))
        time.sleep(PASTE_ENTER_DELAY_S)
        os.write(signin._fd, b"\r")
        with signin._lock:
            signin.state, signin.needs_paste = "waiting", False
        return signin

    def cancel(self, signin_id: str) -> None:
        signin = self._open.get(signin_id)
        if signin is None:
            return
        with signin._lock:
            if signin.state in ("connected", "failed", "expired"):
                return
            signin.state = "cancelled"
        self._stop(signin)

    def _stop(self, signin: SignIn) -> None:
        if signin._pid:
            try:
                os.kill(signin._pid, signal.SIGTERM)
            except OSError:
                pass
        # With a TTY, `docker run -it` does not pass signals to the container:
        # stopping the client alone can leave the CLI running until it times
        # out on its own (merge-coordinator review of 8515e0846). Remove the
        # container itself; a no-op once it has exited (--rm).
        if signin._container:
            self._remove(signin._container)

    @staticmethod
    def _docker_rm(name: str) -> None:
        import subprocess

        try:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=20)
        except Exception:
            pass

    def _read(self, signin: SignIn) -> None:
        try:
            self._read_loop(signin)
        except Exception as exc:  # noqa: BLE001 — never die silently (macOS run 5)
            logger.exception("harness sign-in %s reader failed", signin.id[:6])
            signin.state, signin.detail = "failed", f"The sign-in stopped: {type(exc).__name__}"
            self._stop(signin)

    def _read_loop(self, signin: SignIn) -> None:
        deadline = signin.started_at + TIMEOUT_S
        # poll(), never select(): select() refuses a descriptor above 1024,
        # and a long-running dashboard holds that many; the reader thread
        # died at its first wait, closing the terminal and killing the CLI
        # before its container started (macOS run 5, 2026-12-04).
        poller = select.poll()
        poller.register(signin._fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        try:
            while signin.state not in ("cancelled",):
                if self._now() > deadline:
                    signin.state, signin.detail = "expired", "The sign-in was not finished in time."
                    self._stop(signin)
                    return
                if signin.state == "starting" and self._now() > signin.started_at + START_TIMEOUT_S:
                    signin.state = "failed"
                    signin.detail = (_last_lines(signin._raw)
                                     or "The sign-in did not start: the harness showed nothing.")
                    logger.warning("harness sign-in %s (%s) showed no link in %ss: %s", signin.id[:6],
                                   signin.harness, START_TIMEOUT_S, signin.detail[:400])
                    self._stop(signin)
                    return
                if not poller.poll(1000):
                    continue
                try:
                    chunk = os.read(signin._fd, 4096)
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                signin._raw += chunk.decode("utf-8", "replace")
                seen = parse(signin.harness, signin._raw)
                with signin._lock:
                    if seen["link"] and signin.state == "starting":
                        signin.link, signin.state = seen["link"], "link"
                    if signin.state == "link":
                        signin.needs_paste = signin.needs_paste or seen["needs_paste"]
                        signin.code = signin.code or seen["code"]
                if seen["token"] or seen["auth_json"]:
                    self._finish(signin, token=seen["token"], auth_json=seen["auth_json"])
                    return
            if signin.state not in ("cancelled", "connected"):
                signin.state = "failed"
                signin.detail = _last_lines(signin._raw)
                logger.warning("harness sign-in %s (%s) ended before connecting: %s",
                               signin.id[:6], signin.harness, (signin.detail or "no output")[:400])
        finally:
            self._stop(signin)
            if signin._fd is not None:
                try:
                    os.close(signin._fd)
                except OSError:
                    pass
            # Nothing the CLI printed is kept once the sign-in is over.
            signin._raw = ""

    def _finish(self, signin: SignIn, *, token: str | None, auth_json: str | None) -> None:
        try:
            result = self._seal(signin.harness, signin.org, token=token, auth_json=auth_json)
        except Exception as exc:  # noqa: BLE001
            signin.state, signin.detail = "failed", f"The sign-in worked but could not be saved: {exc}"
            return
        from tools.graph import credential_import

        if result is not None and result.status in credential_import.USABLE_STATUSES:
            signin.became = getattr(result, "account_id", None)
            signin.state, signin.account = "connected", result.account
        else:
            signin.state = "failed"
            signin.detail = result.detail if result is not None else "Nothing was saved."


def _last_lines(raw: str, n: int = 6) -> str:
    """The CLI's own last words, for "Technical detail" — never a token."""
    lines = [line.strip() for line in plain(raw).splitlines() if line.strip()]
    text = "\n".join(lines[-n:])
    return _CLAUDE_TOKEN.sub("[token]", text)[:800]


_runner: Runner | None = None


def runner() -> Runner:
    global _runner
    if _runner is None:
        _runner = Runner()
    return _runner
