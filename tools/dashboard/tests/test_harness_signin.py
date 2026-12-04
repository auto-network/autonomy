"""Sign a harness in from the dashboard (tools/dashboard/harness_signin.py).

The parser is fed the CLIs' real output, captured 2026-12-03 from the session
image (claude 2.1.332, codex 0.172.0, grok 1.0.94); the runner is driven by a
fake CLI on a real pseudo-terminal.
"""

from __future__ import annotations

import base64
import os
import pty
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import harness_signin as hs
from tools.graph import credential_import

CLAUDE_URL = "https://claude.ai/oauth/authorize?I_zifpoFZOfrbILZ5m6JyvNxRXhEJU1vZYqnmevtbtF0"
CLAUDE_SCREEN = (
    "\x1b[>4;2mWelcome to Claude Code v2.1.332\r\n"
    "This will guide you through long-lived (1-year) auth token setup\r\n"
    "\x1b[2mBrowser didn't open? Use the url below to sign in (c to\x1b[58Gcopy)\x1b[22m\r\r\n"
    f"\x1b]8;id=146ewck;{CLAUDE_URL}\x07{CLAUDE_URL}\x1b]8;;\x07\r\n"
    "Paste code here if prompted >\r\n"
)
TOKEN = "sk-ant-oat01-" + "A1b2C3d4" * 12
CODEX_SCREEN = (
    "Welcome to Codex [v0.172.0]\r\nFollow these steps to sign in with ChatGPT using device code authorization:\r\n"
    "1. Open this link in your browser and sign in to your account\r\n   https://auth.openai.com/codex/device\r\n"
    "2. Enter this one-time code (expires in 15 minutes)\r\n   HU6W-SPTGA\r\n"
)
GROK_SCREEN = (
    "To sign in, open this URL in your browser:\r\n  https://accounts.x.ai/oauth2/device?user_code=D4JY-ZEPR\r\n"
    "Confirm this code in your browser:\r\n  D4JY-ZEPR\r\nWaiting for authorization...\r\n"
)


def test_claude_link_and_paste_prompt_then_token():
    seen = hs.parse("claude", CLAUDE_SCREEN)
    assert seen["link"] == CLAUDE_URL and seen["needs_paste"] is True and seen["token"] is None
    done = hs.parse("claude", CLAUDE_SCREEN + f"\r\nYour OAuth token (valid for 1 year):\r\n{TOKEN}\r\n")
    assert done["token"] == TOKEN


def test_codex_and_grok_show_a_device_code():
    codex = hs.parse("codex", CODEX_SCREEN)
    assert codex["link"] == "https://auth.openai.com/codex/device" and codex["code"] == "HU6W-SPTGA"
    assert codex["needs_paste"] is False
    grok = hs.parse("grok", GROK_SCREEN)
    assert grok["link"] == "https://accounts.x.ai/oauth2/device?user_code=D4JY-ZEPR" and grok["code"] == "D4JY-ZEPR"


def test_a_device_login_returns_its_auth_file_framed():
    blob = base64.b64encode(b'{"tokens": {"access_token": "x"}}').decode()
    text = CODEX_SCREEN + f"\r\n{hs._AUTH_BEGIN}\r\n{blob[:20]}\r\n{blob[20:]}\r\n{hs._AUTH_END}\r\n"
    assert hs.parse("codex", text)["auth_json"] == '{"tokens": {"access_token": "x"}}'


def test_the_container_is_throwaway_and_mounts_nothing():
    argv = hs.docker_argv("claude")
    assert argv[:3] == ["docker", "run", "--rm"] and "-v" not in argv and "--volume" not in argv
    assert argv[-1] == "claude setup-token" and hs.IMAGE in argv


def test_technical_detail_never_carries_a_token():
    assert TOKEN not in hs._last_lines(f"error near {TOKEN}\r\n")


class FakeCli:
    """A pseudo-terminal pair: the runner reads the master, the test plays the CLI."""

    def __init__(self):
        self.master, self.slave = pty.openpty()

    def spawn(self, argv):
        self.argv = argv
        return None, self.master

    def say(self, text):
        os.write(self.slave, text.encode())

    def heard(self, wait=0.6):
        """Everything the runner wrote within *wait* seconds (never blocks)."""
        import select
        out, end = b"", time.time() + wait
        while time.time() < end:
            ready, _, _ = select.select([self.slave], [], [], 0.05)
            if ready:
                out += os.read(self.slave, 4096)
        return out.decode()


def _wait(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_claude_sign_in_end_to_end_seals_the_token_and_keeps_no_output():
    cli, sealed = FakeCli(), []

    def seal(harness, org, *, token, auth_json):
        sealed.append((harness, org, token))
        return credential_import.HarnessResult("claude", credential_import.STATUS_IMPORTED, "ok", "you@example.com")

    runner = hs.Runner(spawn=cli.spawn, seal=seal, remove=lambda name: None)
    signin = runner.start("claude")
    cli.say(CLAUDE_SCREEN)
    assert _wait(lambda: signin.state == "link" and signin.needs_paste)
    assert signin.view()["link"] == CLAUDE_URL
    runner.paste(signin.id, "abc123#state456")
    heard = cli.heard()
    # The code, then Enter as its own keystroke (Ink treats one write as a paste).
    assert heard.replace("\r", "").replace("\n", "").startswith("abc123#state456")
    assert signin.state == "waiting"
    cli.say(f"\r\n{TOKEN}\r\n")
    assert _wait(lambda: signin.state == "connected")
    assert signin.account == "you@example.com" and sealed == [("claude", None, TOKEN)]
    assert _wait(lambda: signin._raw == "")
    assert TOKEN not in repr(signin.view())


def test_deposit_seals_into_the_organization_and_renew_reuses_the_flow():
    cli, sealed = FakeCli(), []
    runner = hs.Runner(spawn=cli.spawn, remove=lambda name: None, seal=lambda h, org, **k: sealed.append(org) or
                       credential_import.HarnessResult(h, credential_import.STATUS_IMPORTED, "ok", "x"))
    signin = runner.start("codex", org="anchore", purpose="deposit")
    blob = base64.b64encode(b"{}").decode()
    cli.say(CODEX_SCREEN + f"{hs._AUTH_BEGIN}\r\n{blob}\r\n{hs._AUTH_END}\r\n")
    assert _wait(lambda: signin.state == "connected") and sealed == ["anchore"]


def test_a_sign_in_not_finished_in_time_expires(monkeypatch):
    clock = {"t": 1000.0}
    cli = FakeCli()
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, now=lambda: clock["t"], remove=lambda name: None)
    signin = runner.start("grok")
    cli.say(GROK_SCREEN)
    assert _wait(lambda: signin.state == "link" and signin.code == "D4JY-ZEPR")
    clock["t"] += hs.TIMEOUT_S + 1
    assert _wait(lambda: signin.state == "expired")


def test_cancel_and_bad_codes():
    cli, removed = FakeCli(), []
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, remove=removed.append)
    signin = runner.start("claude")
    cli.say(CLAUDE_SCREEN)
    assert _wait(lambda: signin.needs_paste)
    with pytest.raises(ValueError):
        runner.paste(signin.id, "evil\r\nrm -rf /")
    runner.cancel(signin.id)
    assert signin.state == "cancelled"
    # The container itself is removed: `docker run -it` does not forward the
    # client's SIGTERM (merge-coordinator review).
    assert removed and removed[0] == signin._container and signin._container in cli.argv
    with pytest.raises(LookupError):
        runner.paste(signin.id, "late")


def test_a_cli_that_never_shows_a_link_fails_visibly():
    """The macOS run sat on "Opening Claude's sign-in…" with nothing running."""
    clock = {"t": 1000.0}
    cli = FakeCli()
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, now=lambda: clock["t"], remove=lambda n: None)
    signin = runner.start("claude")
    cli.say("Error: cannot connect to the Docker daemon\r\n")
    time.sleep(0.2)
    clock["t"] += hs.START_TIMEOUT_S + 1
    assert _wait(lambda: signin.state == "failed")
    assert "Docker daemon" in signin.detail


def test_the_real_spawn_runs_a_program_on_a_terminal():
    """Popen on a pseudo-terminal (never pty.fork in the threaded dashboard)."""
    import select
    pid, fd = hs._spawn(["sh", "-c", "printf 'cols:'; stty size"])
    out, end = b"", time.time() + 5
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 0.5)
        if r:
            try:
                chunk = os.read(fd, 1024)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
    os.close(fd)
    assert b"cols:" in out and f"{hs.ROWS} {hs.COLUMNS}".encode() in out


def test_the_reader_works_on_a_descriptor_above_1024():
    """macOS run 5: a long-running dashboard handed the terminal a descriptor
    above 1024; select() refused it and the reader died silently."""
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard < 1100:
        pytest.skip("cannot open a descriptor above 1024 here")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1100), hard))
    cli = FakeCli()
    high = os.dup2(cli.master, 1050)
    runner = hs.Runner(spawn=lambda argv: (None, high), seal=lambda *a, **k: None, remove=lambda n: None)
    signin = runner.start("grok")
    cli.say(GROK_SCREEN)
    assert _wait(lambda: signin.state == "link" and signin.code == "D4JY-ZEPR")
    runner.cancel(signin.id)
