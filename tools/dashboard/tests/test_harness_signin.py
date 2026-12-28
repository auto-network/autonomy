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
    assert argv[:2] == ["docker", "run"] and "--rm" in argv and "-v" not in argv and "--volume" not in argv
    assert argv[-1] == "claude setup-token" and hs.IMAGE in argv
    assert argv[argv.index("--label") + 1] == "autonomy.signin=1"   # deploy/remove.sh finds it by this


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

    runner = hs.Runner(image_ready=lambda **_: True, spawn=cli.spawn, seal=seal, remove=lambda name: None)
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
    runner = hs.Runner(image_ready=lambda **_: True, spawn=cli.spawn, remove=lambda name: None, seal=lambda h, org, **k: sealed.append(org) or
                       credential_import.HarnessResult(h, credential_import.STATUS_IMPORTED, "ok", "x"))
    signin = runner.start("codex", org="anchore", purpose="deposit")
    blob = base64.b64encode(b"{}").decode()
    cli.say(CODEX_SCREEN + f"{hs._AUTH_BEGIN}\r\n{blob}\r\n{hs._AUTH_END}\r\n")
    assert _wait(lambda: signin.state == "connected") and sealed == ["anchore"]


def test_a_sign_in_not_finished_in_time_expires(monkeypatch):
    clock = {"t": 1000.0}
    cli = FakeCli()
    runner = hs.Runner(image_ready=lambda **_: True, spawn=cli.spawn, seal=lambda *a, **k: None, now=lambda: clock["t"], remove=lambda name: None)
    signin = runner.start("grok")
    cli.say(GROK_SCREEN)
    assert _wait(lambda: signin.state == "link" and signin.code == "D4JY-ZEPR")
    clock["t"] += hs.TIMEOUT_S + 1
    assert _wait(lambda: signin.state == "expired")


def test_cancel_and_bad_codes():
    cli, removed = FakeCli(), []
    runner = hs.Runner(image_ready=lambda **_: True, spawn=cli.spawn, seal=lambda *a, **k: None, remove=removed.append)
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
    runner = hs.Runner(image_ready=lambda **_: True, spawn=cli.spawn, seal=lambda *a, **k: None, now=lambda: clock["t"], remove=lambda n: None)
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
    runner = hs.Runner(image_ready=lambda **_: True, spawn=lambda argv: (None, high), seal=lambda *a, **k: None, remove=lambda n: None)
    signin = runner.start("grok")
    cli.say(GROK_SCREEN)
    assert _wait(lambda: signin.state == "link" and signin.code == "D4JY-ZEPR")
    runner.cancel(signin.id)


# ── the image isn't there yet (seen 2026-12-24 on a fresh install) ────────

class Cli(FakeCli):
    """One that shows its screen as soon as it is started."""

    def __init__(self, screen):
        super().__init__()
        self.screen = screen

    def spawn(self, argv):
        self.say(self.screen)
        return super().spawn(argv)


class Image:
    """What a look at the session image answers, and who asked."""

    def __init__(self, *answers):
        self.answers, self.begins = list(answers), []

    def look(self, begins=False):
        self.begins.append(begins)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(hs, "LOOK_AGAIN_S", 0.02)


@pytest.mark.parametrize("harness, screen", [("claude", CLAUDE_SCREEN), ("codex", CODEX_SCREEN), ("grok", GROK_SCREEN)])
def test_it_waits_for_the_image_and_goes_on_by_itself(quick, harness, screen):
    image, cli = Image(False), Cli(screen)
    clock = {"t": 0.0}
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, remove=lambda n: None, now=lambda: clock["t"],
                       image_ready=image.look)
    signin = runner.start(harness)
    assert signin.view()["state"] == "preparing" and image.begins[0] is True
    _wait(lambda: len(image.begins) > 3)
    assert not any(image.begins[1:]) and signin._pid is None
    clock["t"] = 700.0  # as long as the build takes; the sign-in's own time begins after it
    runner.get(signin.id)
    image.answers = [True]
    assert _wait(lambda: signin.state == "link")
    runner.cancel(signin.id)


def test_a_build_that_failed_is_said_in_its_own_words_and_another_try_begins_a_new_one(quick):
    from tools.dashboard.launch_failures import LaunchFailure

    failed = LaunchFailure("images-no-space")
    image, cli = Image(False, failed), Cli(CLAUDE_SCREEN)
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, remove=lambda n: None, image_ready=image.look)
    signin = runner.start("claude")
    assert _wait(lambda: signin.state == "failed")
    assert signin.view()["reason"] == (
        "Your sessions could not be prepared: this computer has too little free disk space.") and signin.detail is None and signin._pid is None
    image.answers = [True]
    again = runner.start("claude")
    assert again.id != signin.id and image.begins[-1] is True and _wait(lambda: again.state == "link")
    runner.cancel(again.id)


@pytest.mark.parametrize("answers", [(OSError("no answer"), True), (False, OSError("no answer"), RuntimeError("row"), True)],
                         ids=["the first look", "a later one"])
def test_a_look_that_fails_is_no_answer_and_it_looks_again(quick, answers):
    """Docker may not answer for a moment; the sign-in must not wait for good."""
    image, cli = Image(*answers), Cli(CLAUDE_SCREEN)
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, remove=lambda n: None, image_ready=image.look)
    signin = runner.start("claude")
    assert signin.state == "preparing"
    assert _wait(lambda: signin.state == "link")
    runner.cancel(signin.id)


def test_a_page_opened_again_finds_what_waits_and_nothing_starts_while_nobody_looks(quick, monkeypatch):
    clock, image, cli = {"t": 0.0}, Image(False), Cli(CLAUDE_SCREEN)
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, remove=lambda n: None, now=lambda: clock["t"],
                       image_ready=image.look)
    assert runner.current() is None
    signin = runner.start("claude")
    assert runner.start("claude") is signin           # a second tap, another tab
    assert runner.start("claude", purpose="renew") is not signin
    clock["t"] = 300.0                                # the page is closed
    image.answers = [True]
    time.sleep(0.1)
    assert signin.state == "preparing" and signin._pid is None  # its link would only run out
    assert runner.current() is signin                 # opened again
    assert _wait(lambda: signin.state == "link") and runner.current() is signin
    runner.cancel(signin.id)
    assert runner.current() is None
    for left in runner._open.values():
        runner.cancel(left.id)


def test_taken_back_or_forgotten_it_never_starts(quick):
    clock, image, cli = {"t": 0.0}, Image(False), Cli(CLAUDE_SCREEN)
    runner = hs.Runner(spawn=cli.spawn, seal=lambda *a, **k: None, remove=lambda n: None, now=lambda: clock["t"],
                       image_ready=image.look)
    back, forgotten = runner.start("claude"), runner.start("codex")
    runner.cancel(back.id)
    clock["t"] = hs.FORGOTTEN_S + 1.0
    assert _wait(lambda: forgotten.state == "cancelled")
    image.answers = [True]
    time.sleep(0.1)
    assert (back.state, back._pid, forgotten._pid) == ("cancelled", None, None)


def test_a_missing_image_is_never_looked_for_on_the_internet():
    assert "--pull=never" in hs.docker_argv("claude")


def test_the_real_look_asks_as_a_waiting_session_does(monkeypatch):
    from tools.dashboard import image_build_worker

    asked = []
    monkeypatch.setattr(image_build_worker, "look", lambda image, org, *, begins=False: asked.append((image, begins)) or True)
    assert hs._image_ready(begins=True) is True and asked == [("autonomy-session", True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["cancel", "paste"])
async def test_docker_and_the_pause_before_enter_dont_hold_the_dashboard_up(monkeypatch, what):
    """Seen 2026-12-24: 0.6 s for one ``docker rm`` on the main loop."""
    import asyncio
    import threading

    from tools.dashboard.plugins.getting_started.entrypoints import api

    on = []
    slow = lambda *a: on.append(threading.get_ident()) or SimpleNamespace(view=dict)
    monkeypatch.setattr(api, "require_global_api_authority", lambda request: None)
    monkeypatch.setattr(hs, "runner", lambda: SimpleNamespace(cancel=slow, paste=slow))

    async def body():
        return {"code": "x"}
    request = SimpleNamespace(path_params={"signin_id": "one"}, json=body)
    answer = await getattr(api, f"signin_{what}")(request)
    assert answer.status_code == 200 and on and on[0] != threading.get_ident()


# ── one account's sign-in, renewed ────────────────────────────────────────

@pytest.mark.parametrize("asked,became,same", [
    ("org-a", "org-a", True), ("org-a", "org-b", False), ("setup-1", "setup-1", True),
    ("org-a", "setup-2", None), ("setup-1", "org-a", None), ("org-a", None, None)])
def test_a_renewal_says_whether_it_was_the_same_account_only_where_that_is_known(asked, became, same):
    signin = hs.SignIn(id="x", harness="claude", org=None, purpose="renew", started_at=0, renews=(asked, "Work"), became=became)
    view = signin.view()
    assert view["same"] is same and view["renews"] == {"account_id": asked, "name": "Work"}
    assert hs.SignIn(id="y", harness="claude", org=None, purpose="onboarding", started_at=0).view()["renews"] is None


def test_a_renewal_is_found_again_by_its_account_and_never_taken_for_the_set_ups():
    runner = hs.Runner(spawn=lambda argv: (_ for _ in ()).throw(OSError()), image_ready=lambda **_k: False)
    renewal = runner.start("claude", purpose="renew", renews=("org-a", "Work"))
    assert runner.start("claude", purpose="renew", renews=("org-a", "Work")) is renewal
    assert runner.start("claude", purpose="renew", renews=("org-b", "Home")) is not renewal
    assert runner.current("org-a") is renewal and runner.current("org-c") is None and runner.current() is None
    for one in list(runner._open):
        runner.cancel(one)


@pytest.mark.asyncio
@pytest.mark.parametrize("account,status", [("org-a", 200), ("org-z", 404), (7, 404), (None, 200)])
async def test_the_page_names_the_account_and_only_one_of_the_operators_own_is_taken(monkeypatch, account, status):
    from tools.dashboard.plugins.getting_started.entrypoints import api
    from tools.graph import harness_credentials as hv

    began = []
    own = [SimpleNamespace(id="org-a", get=lambda part: {"alias": "Work"}[part])]
    monkeypatch.setattr(api, "require_global_api_authority", lambda request: None)
    monkeypatch.setattr(hv, "list_public", lambda harness, **_k: own)
    monkeypatch.setattr(hs, "runner", lambda: SimpleNamespace(
        start=lambda harness, **more: began.append(more) or SimpleNamespace(view=dict)))

    async def body():
        return {"harness": "claude", "purpose": "renew", **({"account": account} if account is not None else {})}
    assert (await api.signin_start(SimpleNamespace(json=body))).status_code == status
    assert began == ([{"org": None, "purpose": "renew", "renews": ("org-a", "Work") if account else None}] if status == 200 else [])


def test_a_finished_renewal_knows_the_account_it_was_saved_as():
    runner = hs.Runner(seal=lambda *a, **k: credential_import.HarnessResult(
        "claude", credential_import.STATUS_IMPORTED, "sealed", None, "org-b"))
    signin = hs.SignIn(id="x", harness="claude", org=None, purpose="renew", started_at=0, renews=("org-a", "Work"))
    runner._finish(signin, token=TOKEN, auth_json=None)
    assert (signin.state, signin.view()["same"]) == ("connected", False)
