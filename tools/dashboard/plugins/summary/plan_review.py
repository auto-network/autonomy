"""The librarian's reviews on the operator's Claude plan instead of OpenRouter.

Measured on Home, 2026-12-22: `claude -p` with Haiku and no tools gives a
verdict in 4.3 s at the median (slowest 9.2), about what OpenRouter takes.
Three ways, by ``session.summary.config`` ``review_on``:

* ``openrouter``: as before;
* ``compare``: OpenRouter decides, the plan reviews the same text at the same
  time, and Activity shows both, so the switch can be judged on real ones;
* ``plan``: the plan decides, and OpenRouter steps in when it cannot.

The account is the one the dashboard's own chooser picks for its jobs, and its
sign-in is opened by the launcher's helper. The dashboard's own container has
no claude, so a reading runs in a container of the sessions' image that is gone
afterwards. The sign-in goes in through standard input: it stands on no command
line and in no container's settings, and is not kept or logged.
"""
from __future__ import annotations

import json
import logging
import secrets
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from tools.summaryview.contract import RenderResult, Usage

logger = logging.getLogger(__name__)
MODEL = "claude-haiku-5-5"
TIMEOUT_S = 25                  # then OpenRouter; an ask shows after two minutes whatever happens
TOKEN_FILE = "env.CLAUDE_CODE_OAUTH_TOKEN"


class PlanUnavailable(RuntimeError):
    """The plan cannot review right now; the message carries no secret."""


def sign_in() -> tuple[str, str]:
    """(account id, setup token) of the account the dashboard would launch on."""
    from agents import session_launcher
    chosen, _why = session_launcher.choose("claude")
    if chosen is None:
        raise PlanUnavailable("no Claude account is usable on this machine")
    opened = session_launcher.open_launch_signins("claude", chosen.id)
    token = opened.get(TOKEN_FILE) if isinstance(opened, dict) else None
    if not token:
        raise PlanUnavailable(f"the Claude account {chosen.id} has no setup token to sign in with")
    return chosen.id, token.decode().strip()


#: What runs beside claude: each text is one reply of `claude -p` without
#: tools, settings or a saved session, in an empty home, so nothing of the
#: machine reaches the prompt. Everything it needs comes on standard input.
PROGRAM = """
import json, os, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
d = json.load(sys.stdin)
def one(text):
    with tempfile.TemporaryDirectory(prefix="plan-review-") as home:
        try:
            p = subprocess.run(["claude", "-p", "--model", d["model"], "--system-prompt", d["primer"], "--tools", "",
                                "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
                                "--no-session-persistence", "--output-format", "json"],
                               input=text, capture_output=True, text=True, timeout=d["timeout"], cwd=home,
                               env={"PATH": os.environ.get("PATH", ""), "HOME": home, "CLAUDE_CODE_OAUTH_TOKEN": d["token"]})
        except subprocess.TimeoutExpired:
            return {"late": True}
        return {"code": p.returncode, "out": p.stdout}
with ThreadPoolExecutor(d["at_once"]) as pool:
    print(json.dumps(list(pool.map(one, d["texts"]))))
"""
AT_ONCE = 4
START_S = 30                    # for the container itself, beside the readings
#: No volume, no Docker, nothing written but in memory, no log kept. It ends by
#: itself when the readings do or their time is up, also without the dashboard.
CLOSED = ("--memory", "3g", "--memory-swap", "3g", "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
          "--read-only", "--tmpfs", "/tmp:rw,exec,mode=1777,size=512m", "--log-driver", "none")


def container(name: str) -> list[str]:
    from tools.dashboard.harness_signin import IMAGE
    return ["docker", "run", "--rm", "-i", "--init", "--pull=never", "--name", name, *CLOSED,
            "-e", "HOME=/tmp", "-w", "/tmp", "--entrypoint", "python3", IMAGE, "-c", PROGRAM]


class PlanRenderer:
    """Replies from `claude -p`: where claude is installed there, else in a
    container of the sessions' image, one for all texts of a call."""

    def __init__(self, *, sign_in: Callable[[], tuple[str, str]] = sign_in, run=subprocess.run, which=shutil.which,
                 model: str = MODEL, timeout: float = TIMEOUT_S) -> None:
        self.sign_in, self.run, self.which, self.model, self.timeout = sign_in, run, which, model, timeout
        self.id = f"plan:{model}"

    def render(self, req) -> RenderResult:
        [out] = self.render_all(req.primer, [req.new_markdown])
        if isinstance(out, PlanUnavailable):
            raise out
        return out

    def render_all(self, primer: str, texts: list[str]) -> list[RenderResult | PlanUnavailable]:
        """One reply for each text, or why there is none. Raises PlanUnavailable
        when nothing could run at all."""
        name = f"autonomy-reading-{secrets.token_hex(4)}"
        here = bool(self.which("claude"))
        if not here and not self.which("docker"):
            raise PlanUnavailable("claude is not installed where the dashboard runs, and neither is docker")
        account, token = self.sign_in()
        rounds = -(-len(texts) // AT_ONCE)
        started = time.monotonic()
        try:
            p = self.run([sys.executable, "-c", PROGRAM] if here else container(name), capture_output=True, text=True,
                         timeout=self.timeout * rounds + START_S, input=json.dumps({
                             "model": self.model, "primer": primer, "texts": texts, "timeout": self.timeout, "token": token, "at_once": AT_ONCE}))
        except subprocess.TimeoutExpired:
            if not here:                        # the client is gone, its container may not be
                self.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
            raise PlanUnavailable(f"no reply within {self.timeout * rounds + START_S:.0f} seconds") from None
        took = int((time.monotonic() - started) * 1000)
        try:
            replies = json.loads(p.stdout)
        except ValueError:
            replies = None
        if not isinstance(replies, list) or len(replies) != len(texts):
            said = " ".join((p.stderr or "").replace(token, "\u2026").split())[-200:]
            raise PlanUnavailable(f"the reading ended with {p.returncode}: {said or 'no word why'}")
        return [self._result(r, account, token, took) for r in replies]

    def _result(self, reply: dict, account: str, token: str, took: int) -> RenderResult | PlanUnavailable:
        if reply.get("late"):
            return PlanUnavailable(f"no verdict within {self.timeout} seconds")
        try:
            d = json.loads(reply["out"])
        except ValueError:
            return PlanUnavailable(f"claude -p ended with {reply['code']} and no readable reply")
        if not isinstance(d, dict) or d.get("is_error") or not d.get("result"):
            said = str((d if isinstance(d, dict) else {}).get("result") or "no reply")[:160]
            return PlanUnavailable(said.replace(token, "\u2026"))
        u = d.get("usage") or {}
        read, made = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
        out = RenderResult(output=str(d["result"]), renderer=self.id, model=self.model, provider="anthropic",
                           latency_ms=int(d.get("duration_ms") or took), cost_usd=None,
                           usage=Usage(int(u.get("input_tokens") or 0) + read, int(u.get("output_tokens") or 0), read),
                           call_id=str(d.get("session_id") or ""))
        out.paid_by, out.account, out.cache_creation_tokens = "plan", account, made
        return out


class PlanFirst:
    """The plan decides; the other reviewer when it cannot."""

    def __init__(self, plan, fallback) -> None:
        self.plan, self.fallback = plan, fallback

    def render(self, req) -> RenderResult:
        try:
            return self.plan.render(req)
        except Exception as exc:  # noqa: BLE001
            logger.warning("summary: review on the plan failed (%s); using OpenRouter", exc)
            if self.fallback is None:
                raise
            return self.fallback.render(req)


class SideBySide:
    """The first decides, exactly as if alone; the plan reviews the same text
    meanwhile, and ``on_both(req, decided, plan or None, problem)`` gets both.
    ``on_plan(result, started=)`` gets the plan's reply at once: it was used
    whether or not there is anything to compare it with."""

    def __init__(self, decides, plan, on_both: Callable[..., Any], on_plan: Callable[..., Any] | None = None) -> None:
        self.decides, self.plan, self.on_both = decides, plan, on_both
        self.on_plan = on_plan or (lambda res, **kw: None)

    def render(self, req) -> RenderResult:
        got: dict[str, Any] = {}
        decided = threading.Event()

        def other() -> None:
            res, problem, started = None, "", time.time()
            try:
                res = self.plan.render(req)
                self.on_plan(res, started=started)
            except Exception as exc:  # noqa: BLE001
                problem = str(exc)[:200]
            decided.wait(180)
            if "res" in got:
                try:
                    self.on_both(req, got["res"], res, problem)
                except Exception:  # noqa: BLE001 — the comparison never touches the review
                    logger.warning("summary: a review comparison was not recorded", exc_info=True)
        threading.Thread(target=other, name="plan-review", daemon=True).start()
        try:
            got["res"] = self.decides.render(req)
            return got["res"]
        finally:
            decided.set()


def verdict_of(res) -> str:
    """What a reply decided, in one word for the comparison."""
    from tools.summaryview import catalog
    try:
        out = catalog.parse_json(res.output)
    except ValueError:
        return "unreadable"
    if out.get("needs_operator") is False and out.get("risk", "none") in ("none", None):
        return "not for the operator"
    return "sent back" if out.get("verdict") == "return" else "ok"
