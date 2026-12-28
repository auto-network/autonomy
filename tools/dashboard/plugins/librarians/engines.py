"""Who reads for a librarian: a model on this computer, or the Claude plan.

A librarian names ``local`` or ``plan``. There is no way from one to the other:
text meant for the own computer is sent to no company when the engine is away,
it waits. The engine is any server that speaks the OpenAI-compatible call
(llama.cpp, Ollama, vLLM), and only one on this computer or beside it in Docker.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import subprocess
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable
from urllib.parse import urlsplit

from tools.dashboard.plugins.librarians.librarian import LOCAL, PLAN, Question
from tools.summaryview.contract import RenderRequest
from tools.summaryview.renderers import LLMRenderer, RenderError

logger = logging.getLogger(__name__)
REPLY_TOKENS = 600


class Away(RuntimeError):
    """Nobody can read now; the text waits."""


class Unanswered(RuntimeError):
    """The engine is there, and gave no reply to any of these texts."""


_NETWORKS: tuple[float, tuple] = (float("-inf"), ())


def docker_networks() -> tuple:
    """The networks Docker made on this computer, asked every ten minutes."""
    global _NETWORKS
    if time.monotonic() - _NETWORKS[0] > 600:
        try:
            ids = subprocess.run(["docker", "network", "ls", "-q"], capture_output=True, text=True, timeout=20, check=True).stdout.split()
            out = subprocess.run(["docker", "network", "inspect", "-f", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", *ids], capture_output=True, text=True, timeout=20, check=True).stdout
            _NETWORKS = time.monotonic(), tuple(ipaddress.ip_network(n) for n in out.split())
        except (OSError, subprocess.SubprocessError, ValueError):
            logger.info("librarians: Docker's networks can't be read; only this computer itself counts", exc_info=True)
            _NETWORKS = time.monotonic(), ()
    return _NETWORKS[1]


def on_this_computer(endpoint: str) -> bool:
    """Whether the address is this computer or a container beside it. A name
    that leads anywhere else is refused, whatever it is called."""
    host = urlsplit(endpoint).hostname or ""
    try:
        found = {i[4][0] for i in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    ips = [ipaddress.ip_address(a.partition("%")[0]) for a in found if a]
    return bool(ips) and all(ip.is_loopback or any(ip.version == n.version and ip in n for n in docker_networks()) for ip in ips)


def alive(endpoint: str) -> bool:
    """Whether an engine answers there at all."""
    try:
        with urllib.request.urlopen(endpoint.rstrip("/") + "/models", timeout=10) as resp:
            return resp.status == 200
    except OSError:
        return False


class LocalEngine(LLMRenderer):
    """One model on this computer. The reply is held to the question's schema."""

    def __init__(self, *, endpoint: str, model: str, schema: dict, timeout_s: int = 180, opener=None) -> None:
        if not on_this_computer(endpoint):
            raise Away("the engine's address is not on this computer")
        super().__init__(model=model, endpoint=endpoint, provider="local", max_tokens=REPLY_TOKENS, timeout_s=timeout_s, opener=opener)
        self.schema = schema

    def _body(self, req: RenderRequest) -> dict:
        return {"model": self.model, "temperature": 0, "max_tokens": self.max_tokens, 
                # Without thinking, said both ways: llama.cpp and vLLM read the first, Ollama the second. A model
                # that thinks uses up the reply's length and answers nothing.
                "chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none",
                "messages": [{"role": "system", "content": req.primer}, {"role": "user", "content": req.new_markdown}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "strict": True, "schema": self.schema}}}


def ask(question: Question, texts: list[str], *, engine: dict | None, on_call: Callable[[dict], Any],
        stop: Callable[[], bool] = lambda: False, local=LocalEngine, plan=None) -> list[dict | Exception]:
    """The model's reply to each text, as JSON, or why there is none. Raises
    Away when nobody can read at all or *stop* says so between calls, and
    Unanswered when the engine is there and replied to none of them."""
    from tools.dashboard.plugins.summary import asks
    if question.by == PLAN:
        from tools.dashboard.plugins.summary import plan_review
        reader = (plan or plan_review.PlanRenderer)(model=question.model, timeout=90)
        started = time.time()
        try:
            got = reader.render_all(question.primer, texts)
        except plan_review.PlanUnavailable as exc:
            raise Away(str(exc)) from None
    elif question.by == LOCAL:
        if not engine or not engine.get("endpoint"):
            raise Away("no engine is set up on this computer")
        reader = local(endpoint=engine["endpoint"], model=str(engine.get("model") or ""), schema=question.schema)
        started = time.time()

        def one(text: str):
            if stop():
                return Away("stopped: the computer is needed for something else")
            try:
                return reader.render(RenderRequest(mode="keyframe", new_markdown=text, kit_version="", primer_version="", primer=question.primer))
            except RenderError as exc:
                return exc
        with ThreadPoolExecutor(max(1, int(engine.get("at_once") or 1))) as pool:
            got = list(pool.map(one, texts))
        for res in got:
            if not isinstance(res, Exception):
                res.paid_by = "local"
    else:
        raise ValueError(f"nobody is called {question.by!r}")
    for res in got:                             # used, whatever becomes of the others
        if not isinstance(res, Exception):
            on_call(asks.call_record(res, started=started))
    if away := next((r for r in got if isinstance(r, Away)), None):
        raise away
    if got and all(isinstance(r, Exception) for r in got):
        there = question.by == PLAN or alive(engine["endpoint"])
        raise (Unanswered if there else Away)(str(got[0]))
    return [r if isinstance(r, Exception) else _json(r.output) for r in got]


def _json(text: str) -> dict | Exception:
    from tools.summaryview import catalog
    try:
        out = catalog.parse_json(text)
    except ValueError as exc:
        return exc
    return out if isinstance(out, dict) else ValueError("the reply is no object")
