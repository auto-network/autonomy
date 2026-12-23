"""A refusal over money is final: one request, no second model (auto-ks1kt)."""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

from tools.inference import openrouter
from tools.summaryview import pipeline
from tools.summaryview.contract import RenderError, RenderRequest, SpendLimitReached
from tools.summaryview.renderers import LLMRenderer

REQ = RenderRequest(mode="keyframe", new_markdown="# x", kit_version="k", primer_version="p", primer="p")
BUDGET = {"limit_source": "openrouter_key_limit", "limit_usd": 5, "resets_at": "2026-12-23T00:00:00Z"}


def _renderer(status, metadata=None, *, headers=None, in_band=False, provider=""):
    sent = []

    def open_(request, **kw):
        sent.append(request)
        body = json.dumps({"error": {"code": status, "message": "no", **({"metadata": metadata} if metadata else {})}}).encode()
        if in_band:
            return io.BytesIO(body)
        raise urllib.error.HTTPError(request.full_url, status, "no", headers or {}, io.BytesIO(body))
    r = LLMRenderer(model="anthropic/claude-haiku-5.5", opener=open_, provider=provider, api_key=lambda: "sk-x")
    r.sent = sent
    return r


@pytest.mark.parametrize("in_band", [False, True])
@pytest.mark.parametrize("status", [402, 403])
def test_a_spent_budget_is_final_whatever_the_status(status, in_band):
    r = _renderer(status, BUDGET, in_band=in_band)
    with pytest.raises(SpendLimitReached, match=r"limit of \$5 is reached; it opens again at 2026-12-23"):
        r.render(REQ)
    assert len(r.sent) == 1


def test_an_empty_balance_is_final():
    for metadata in (None, {"limit_source": "openrouter_credits"}):
        with pytest.raises(SpendLimitReached, match="balance"):
            _renderer(402, metadata).render(REQ)


@pytest.mark.parametrize("status, metadata, headers", [
    (402, {"limit_source": "openrouter_in_flight_budget"}, {"Retry-After": "3"}), (402, None, {"Retry-After": "3"}),
    (403, None, None), (429, None, None), (500, None, None)])
def test_other_refusals_are_not_about_the_limit(status, metadata, headers):
    with pytest.raises(RenderError) as e:
        _renderer(status, metadata, headers=headers).render(REQ)
    assert not isinstance(e.value, SpendLimitReached)


def test_another_provider_is_not_read_as_openrouter():
    with pytest.raises(RenderError) as e:
        _renderer(402, provider="openai-compatible").render(REQ)
    assert not isinstance(e.value, SpendLimitReached)


def _page(delta, keyframe):
    prev = pipeline.Previous(gen=1, html="<k-page></k-page>", markdown="# x\n\n## Now\n- a", overview_rev=1,
                             kit_version="k", primer_version="p", deltas_since_keyframe=2)
    return pipeline.generate(session="s", new_markdown="# x\n\n## Now\n- b", overview_rev=2, prev=prev,
                             keyframe=keyframe, delta=delta, force_mode="delta")


def test_a_page_is_not_tried_again_with_the_larger_model():
    delta, keyframe = _renderer(403, BUDGET), _renderer(403, BUDGET)
    row, = _page(delta, keyframe)
    assert (len(delta.sent), len(keyframe.sent)) == (1, 0)
    assert row["outcome"] == "error" and "spending limit" in row["error"] and row["deltas_since_keyframe"] == 2
    delta, keyframe = _renderer(500), _renderer(500)
    assert len(_page(delta, keyframe)) == 2 and len(keyframe.sent) == 1        # any other failure still is


def test_the_session_client_stops_and_says_so(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret")
    sent = []

    def refuse(request, timeout):
        sent.append(1)
        raise urllib.error.HTTPError(request.full_url, 403, "no", {}, io.BytesIO(json.dumps(
            {"error": {"code": 403, "message": "no", "metadata": BUDGET}}).encode()))
    monkeypatch.setattr(openrouter.urllib.request, "urlopen", refuse)
    with pytest.raises(openrouter.LimitReached, match="Do not try again"):
        openrouter.chat("m", "hi")
    assert sent == [1]


def test_the_session_client_prints_what_a_call_cost(monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(openrouter, "request", lambda method, path, body=None, **kw: asked.append(body) or {
        "model": "m", "choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 2, "cost": 0.0012}})
    openrouter.main(["chat", "--model", "m", "--prompt", "x"])
    assert "cost $0.001200" in capsys.readouterr().err and asked[0]["usage"] == {"include": True}
    assert openrouter.cost_of({"usage": {}}) == "cost not reported"


def test_without_a_key_nothing_leaves():
    sent = []
    r = LLMRenderer(model="m", api_key=lambda: None, opener=lambda *a, **k: sent.append(a))
    with pytest.raises(RenderError, match="nothing was sent"):
        r.render(REQ)
    assert sent == []
