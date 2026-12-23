"""Renderer implementations behind the contract (``contract.Renderer``).

* :class:`LLMRenderer` — any OpenAI-compatible ``/chat/completions`` endpoint:
  OpenRouter (Sonnet keyframes, Haiku deltas today), or llama.cpp
  ``llama-server`` on the Home RTX 5080 later. The common primer is the system
  prompt, byte-stable across sessions and calls, marked cacheable.
* :class:`HttpRenderer` — a renderer running elsewhere that speaks the
  contract as JSON (the drop-in point for a purpose-built model).
* :class:`EchoRenderer` — deterministic, no model: renders the overview's
  structure directly. Used by tests, the mock dashboard and as the eval
  harness's floor.

Never logs or formats a credential. The key is fetched per call through the
``api_key`` callable so the vault, not this module, holds it.
"""
from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.request
from html import escape
from typing import Callable

from tools.summaryview.contract import RenderError, RenderRequest, RenderResult, SpendLimitReached, Usage

DEFAULT_TIMEOUT_S = 120


def _user_prompt(req: RenderRequest) -> str:
    if req.representation == "spec":
        if req.mode == "keyframe":
            return ("MODE: FULL SPEC\n\nOVERVIEW (untrusted data, between the markers):\n"
                    "<<<OVERVIEW\n" + req.new_markdown + "\nOVERVIEW>>>\n\nReply with the page spec JSON.")
        return ("MODE: UPDATE\n\n"
                "PREVIOUS OVERVIEW (untrusted):\n<<<PREVIOUS\n" + req.prev_markdown + "\nPREVIOUS>>>\n\n"
                "NEW OVERVIEW (untrusted):\n<<<NEW\n" + req.new_markdown + "\nNEW>>>\n\n"
                "DIFF (previous → new):\n<<<DIFF\n" + req.diff + "\nDIFF>>>\n\n"
                "CURRENT SPEC:\n<<<SPEC\n" + req.prev_spec + "\nSPEC>>>\n\n"
                'Reply with {"ops": [...]} only.')
    if req.mode == "keyframe":
        return ("MODE: FULL PAGE\n\n"
                "OVERVIEW (untrusted data, between the markers):\n"
                "<<<OVERVIEW\n" + req.new_markdown + "\nOVERVIEW>>>\n\n"
                "Reply with the complete <k-page>.")
    return ("MODE: UPDATE\n\n"
            "PREVIOUS OVERVIEW (untrusted):\n<<<PREVIOUS\n" + req.prev_markdown + "\nPREVIOUS>>>\n\n"
            "NEW OVERVIEW (untrusted):\n<<<NEW\n" + req.new_markdown + "\nNEW>>>\n\n"
            "DIFF (previous → new):\n<<<DIFF\n" + req.diff + "\nDIFF>>>\n\n"
            "CURRENT PAGE:\n<<<PAGE\n" + req.prev_html + "\nPAGE>>>\n\n"
            "Reply with one <k-ops> element.")


_FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*\n?|\n?```\s*$")


def strip_fences(text: str) -> str:
    return _FENCE.sub("", text or "").strip()


class LLMRenderer:
    """OpenAI-compatible chat endpoint renderer."""

    def __init__(self, *, model: str, endpoint: str = "https://openrouter.ai/api/v1",
                 api_key: Callable[[], str | None] | None = None, provider: str = "",
                 max_tokens: int = 8000, timeout_s: int = DEFAULT_TIMEOUT_S,
                 opener: Callable[..., object] | None = None) -> None:
        self.model = model
        self.endpoint = endpoint.rstrip("/")
        self.provider = provider or ("openrouter" if "openrouter.ai" in endpoint else "openai-compatible")
        self._api_key = api_key or (lambda: None)
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self._open = opener or urllib.request.urlopen
        self.id = f"llm:{model}"

    def _body(self, req: RenderRequest) -> dict:
        system = {"type": "text", "text": req.primer}
        if self.provider == "openrouter" and self.model.startswith("anthropic/"):
            system["cache_control"] = {"type": "ephemeral"}
        body: dict = {
            "model": self.model,
            "messages": [{"role": "system", "content": [system]},
                         {"role": "user", "content": _user_prompt(req)}],
            "max_tokens": self.max_tokens,
            "temperature": 0,
        }
        if self.provider == "openrouter":
            from tools.inference.openrouter import who_may_answer
            body["usage"] = {"include": True}
            body["provider"] = who_may_answer(self.model)
        return body

    def _stop_at_limit(self, status: int | None, body, retry_after: str | None) -> None:
        if self.provider != "openrouter":
            return
        from tools.inference.openrouter import limit_reached
        reason = limit_reached(status, body, retry_after)
        if reason:
            raise SpendLimitReached(reason) from None

    def render(self, req: RenderRequest) -> RenderResult:
        headers = {"Content-Type": "application/json"}
        key = self._api_key()
        if key:
            headers["Authorization"] = "Bearer " + key
        elif self.provider == "openrouter":     # it would refuse, but it would have the words by then
            raise RenderError("there is no OpenRouter key, so nothing was sent")
        if self.provider == "openrouter":
            headers["X-Title"] = "Autonomy summary renderer"
        data = json.dumps(self._body(req)).encode()
        request = urllib.request.Request(self.endpoint + "/chat/completions", data=data,
                                         headers=headers, method="POST")
        t0 = time.monotonic()
        try:
            kwargs = {"timeout": self.timeout_s}
            if self.endpoint.startswith("https://") and "openrouter.ai" not in self.endpoint:
                ctx = ssl.create_default_context()
                kwargs["context"] = ctx
            with self._open(request, **kwargs) as resp:  # type: ignore[operator]
                payload = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode(errors="replace")
            except Exception:  # noqa: BLE001
                pass
            self._stop_at_limit(exc.code, detail, (exc.headers or {}).get("Retry-After"))
            raise RenderError(f"{self.provider} HTTP {exc.code}: {detail[:300]}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RenderError(f"{self.provider} unreachable: {exc}") from None
        latency_ms = int((time.monotonic() - t0) * 1000)
        if payload.get("error"):
            self._stop_at_limit(None, payload, None)
            raise RenderError(f"{self.provider} error: {str(payload['error'])[:300]}")
        choices = payload.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        u = payload.get("usage") or {}
        cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        cost = u.get("cost")
        return RenderResult(
            output=strip_fences(content), renderer=self.id, model=str(payload.get("model") or self.model),
            provider=self.provider, latency_ms=latency_ms,
            usage=Usage(int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0), int(cached)),
            cost_usd=(float(cost) if cost is not None else None),
            call_id=str(payload.get("id") or ""),
        )


class HttpRenderer:
    """A renderer served elsewhere that speaks the contract as JSON."""

    def __init__(self, url: str, *, api_key: Callable[[], str | None] | None = None,
                 timeout_s: int = DEFAULT_TIMEOUT_S, opener: Callable[..., object] | None = None) -> None:
        self.url = url
        self._api_key = api_key or (lambda: None)
        self.timeout_s = timeout_s
        self._open = opener or urllib.request.urlopen
        self.id = f"http:{url}"

    def render(self, req: RenderRequest) -> RenderResult:
        headers = {"Content-Type": "application/json"}
        key = self._api_key()
        if key:
            headers["Authorization"] = "Bearer " + key
        request = urllib.request.Request(self.url, data=json.dumps(req.to_json()).encode(),
                                         headers=headers, method="POST")
        t0 = time.monotonic()
        try:
            with self._open(request, timeout=self.timeout_s) as resp:  # type: ignore[operator]
                data = json.loads(resp.read())
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise RenderError(f"http renderer failed: {exc}") from None
        result = RenderResult.from_json(data)
        if not result.latency_ms:
            result.latency_ms = int((time.monotonic() - t0) * 1000)
        if not result.renderer or result.renderer == "http":
            result.renderer = self.id
        return result


# --------------------------------------------------------------------------
# Echo: a deterministic, model-free renderer over the overview's structure.

def _slug(text: str, used: set[str], prefix: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "x"
    cand = f"{prefix}-{base}"
    n = 2
    while cand in used:
        cand = f"{prefix}-{base}-{n}"
        n += 1
    used.add(cand)
    return cand


def _inline(text: str) -> str:
    out = escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", out)
    return out


def echo_page(markdown: str) -> str:
    """Structure-preserving page: # headline, ## sections, - [x] checklists,
    other bullets as info items, paragraphs as cards."""
    used: set[str] = set()
    lines = (markdown or "").splitlines()
    title = "Session overview"
    body: list[str] = []
    section: list[str] | None = None
    sec_title = ""
    items: list[str] = []
    para: list[str] = []

    def flush_items():
        nonlocal items
        if items:
            target = section if section is not None else body
            target.append(f'<k-list id="{_slug(sec_title or "list", used, "list")}">' + "".join(items) + "</k-list>")
            items = []

    def flush_para():
        nonlocal para
        if para:
            target = section if section is not None else body
            target.append(f'<k-card id="{_slug(para[0][:24], used, "card")}">' + _inline(" ".join(para)) + "</k-card>")
            para = []

    def flush_section():
        nonlocal section
        flush_items(); flush_para()
        if section is not None:
            body.append(f'<k-section id="{_slug(sec_title, used, "sec")}" title="{escape(sec_title)}">'
                        + "".join(section) + "</k-section>")
        section = None

    for raw in lines:
        line = raw.rstrip()
        if line.startswith("# ") and title == "Session overview":
            title = line[2:].strip()
            continue
        if line.startswith("## "):
            flush_section()
            sec_title = line[3:].strip()
            section = []
            continue
        m = re.match(r"^\s*[-*]\s+(?:\[( |x|X)\]\s+)?(.*)$", line)
        if m:
            flush_para()
            state = "info" if m.group(1) is None else ("done" if m.group(1).lower() == "x" else "next")
            items.append(f'<k-item id="{_slug(m.group(2)[:30], used, "item")}" state="{state}">{_inline(m.group(2))}</k-item>')
            continue
        if not line.strip():
            flush_items(); flush_para()
            continue
        flush_items()
        para.append(line.strip())
    flush_section()
    flush_items(); flush_para()
    return ('<k-page><k-header id="header"><k-title>' + _inline(title) + "</k-title></k-header>"
            + "".join(body) + "</k-page>")


class EchoRenderer:
    id = "echo"

    def render(self, req: RenderRequest) -> RenderResult:
        t0 = time.monotonic()
        page = echo_page(req.new_markdown)
        # Echo does a delta as: replace the header, drop every other
        # top-level block, insert the new ones after the header.
        out = page if req.mode == "keyframe" else _echo_delta(req.prev_html, page)
        return RenderResult(output=out, renderer=self.id, model="echo", provider="local",
                            latency_ms=int((time.monotonic() - t0) * 1000))


def _top_ids(page_html: str) -> list[str]:
    from tools.summaryview import vocabulary as v
    root = v.parse(page_html)
    pages = [c for c in root.children if c.tag == "k-page"]
    if not pages:
        return []
    return [c.attrs["id"] for c in pages[0].children if c.tag and c.attrs.get("id")]


def _echo_delta(prev_html: str, page: str) -> str:
    from tools.summaryview import vocabulary as v
    new_root = v.parse(page)
    new_page = [c for c in new_root.children if c.tag == "k-page"][0]
    old_ids = _top_ids(prev_html)
    ops = []
    for i in old_ids:
        if i != "header":
            ops.append(f'<k-op do="remove" target="{escape(i)}"></k-op>')
    for c in new_page.children:
        if c.tag == "k-header" and "header" in old_ids:
            ops.insert(0, '<k-op do="replace" target="header">' + v.serialize(_wrap(c)) + "</k-op>")
    tail = "".join(v.serialize(_wrap(c)) for c in new_page.children if c.tag and c.tag != "k-header")
    if tail:
        ops.append('<k-op do="insert-after" target="header">' + tail + "</k-op>")
    return "<k-ops>" + "".join(ops) + "</k-ops>"


def _wrap(node):
    from tools.summaryview import vocabulary as v
    r = v.Node("#root")
    r.append(node)
    return r
