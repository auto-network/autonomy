"""Which companies get the text of a request to OpenRouter."""
import io
import json
import re
import urllib.error
from pathlib import Path

import pytest

from tools.disclosure.checks import scanner_text
from tools.inference import openrouter
from tools.summaryview.contract import RenderError, RenderRequest
from tools.summaryview.renderers import LLMRenderer

ANTHROPIC = {"only": ["anthropic"], "allow_fallbacks": False, "data_collection": "deny"}
REQ = RenderRequest(mode="keyframe", new_markdown="# x", kit_version="k", primer_version="p", primer="p")
CLAUDE = "anthropic/claude-haiku-5.5"


def _sent(monkeypatch, call, status=None):
    """The bodies *call* sends, whichever way; answered with *status*, or well."""
    bodies = []

    def answer(request, **_kw):
        bodies.append(json.loads(request.data))
        if status:
            raise urllib.error.HTTPError(request.full_url, status, "no", {}, io.BytesIO(b'{"error": {"message": "No allowed providers are available"}}'))
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": "ok"}}], "usage": {}}).encode())
    monkeypatch.setattr("urllib.request.urlopen", answer)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-x")
    call(answer)
    return bodies


@pytest.mark.parametrize("call", [
    lambda answer: LLMRenderer(model=CLAUDE, opener=answer, api_key=lambda: "k").render(REQ),
    lambda _answer: openrouter.chat(CLAUDE, "hi"),
    lambda _answer: openrouter.chat(CLAUDE, "hi", extra={"provider": {"only": ["azure"], "allow_fallbacks": True}}),       # nobody widens it
    lambda answer: scanner_text.ask("x", CLAUDE, "k", opener=answer)], ids=["reviews", "a session", "a session that asks for more", "the scanner's check"])
def test_a_claude_model_is_answered_by_anthropic_alone(monkeypatch, call):
    body, = _sent(monkeypatch, call)
    assert body["provider"] == ANTHROPIC


def test_another_models_hosts_do_not_collect(monkeypatch):
    body, = _sent(monkeypatch, lambda _answer: openrouter.chat("openai/gpt-4o-mini", "hi"))
    assert body["provider"] == {"data_collection": "deny"}


def test_another_endpoint_gets_no_field_it_does_not_know():
    assert "provider" not in LLMRenderer(model="local", endpoint="http://127.0.0.1:1/v1")._body(REQ)


def test_when_anthropic_cannot_answer_nobody_else_is_asked(monkeypatch):
    """A failed review leaves the fixed checks (asks.py)."""
    def call(answer):
        with pytest.raises(RenderError):
            LLMRenderer(model=CLAUDE, opener=answer, api_key=lambda: "k").render(REQ)
    assert len(_sent(monkeypatch, call, status=404)) == 1


def test_every_place_that_sends_says_who_may_answer():
    root = Path(openrouter.__file__).parents[1]
    senders = {str(p.relative_to(root)) for p in root.rglob("*.py") if "tests" not in p.parts and re.search(r"[\"'].*/chat/completions", p.read_text(errors="replace"))}
    assert senders == {"inference/openrouter.py", "summaryview/renderers.py", "disclosure/checks/scanner_text.py"}
    assert all("who_may_answer(" in (root / p).read_text() for p in senders)
