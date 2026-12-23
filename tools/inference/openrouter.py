#!/usr/bin/env python3
"""Thin OpenRouter client and smoke CLI.

OpenRouter exposes an OpenAI-compatible chat-completions API at
https://openrouter.ai/api/v1. This module is the smallest thing that lets a
session prove the credential path works and run one prompt against one model;
the inference provider registry (graph://5fbf3881-ec5) remains the design of
record for routing and usage accounting and should wrap this when built.

Credential: ``OPENROUTER_API_KEY`` in the environment, injected at launch from
the operator's vault via the workspace row's
``env: {"OPENROUTER_API_KEY": "credential:openrouter.api-key"}``. As a
fallback for host terminals, ``OPENROUTER_API_KEY_FILE`` names a file whose
first line is the key. The key is never printed or logged.

Usage:
  openrouter.py models [--filter SUBSTR] [--limit N]
  openrouter.py chat --model MODEL (--prompt TEXT | --file PATH) [--system TEXT]
                     [--max-tokens N] [--temperature T] [--json]
  openrouter.py smoke            # one cheap call, prints model, latency, usage
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "https://openrouter.ai/api/v1"
APP_HEADERS = {
    "HTTP-Referer": "https://auto.network",
    "X-Title": "Autonomy",
}
SMOKE_MODEL = "openai/gpt-4o-mini"


def api_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        path = os.environ.get("OPENROUTER_API_KEY_FILE", "").strip()
        if path and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                key = fh.readline().strip()
    if not key:
        sys.exit(
            "openrouter: no credential. Launch from a workspace whose row sets "
            "env OPENROUTER_API_KEY to credential:openrouter.api-key, or set "
            "OPENROUTER_API_KEY_FILE on a host terminal."
        )
    return key


class LimitReached(SystemExit):
    """OpenRouter refuses every call for now because of money."""


def who_may_answer(model: str) -> dict:
    """The request's ``provider`` field: which companies may get its text.

    OpenRouter runs one model at several companies and picks one for each call.
    A Claude model is answered by Anthropic alone; if it can't, the call fails
    and goes to nobody else. Of another model's hosts, those that collect what
    they are sent are left out. Every request goes out with this.
    (openrouter.ai/docs/guides/routing/provider-selection, read 2026-12-23.
    ``zdr`` is not set: it leaves out Anthropic's own servers.)"""
    if model.removeprefix("~").startswith("anthropic/"):
        return {"only": ["anthropic"], "allow_fallbacks": False, "data_collection": "deny"}
    return {"data_collection": "deny"}


def limit_reached(status: int | None, body: dict | str, retry_after: str | None = None) -> str | None:
    """Why a refusal is final, in words, or None when it is something else.

    OpenRouter's pages give a spent budget as 403 in one place and 402 in
    another, so ``limit_source`` decides, whatever the status. The exception is
    the budget for calls in flight, which frees itself. A 402 without a source
    is a balance that does not cover the call; with ``Retry-After`` it is not.
    """
    try:
        error = (json.loads(body) if isinstance(body, str) else body).get("error")
        error = error if isinstance(error, dict) else {}
    except (ValueError, AttributeError):
        error = {}
    meta = error.get("metadata") if isinstance(error.get("metadata"), dict) else {}
    source = meta.get("limit_source")
    if source == "openrouter_in_flight_budget":
        return None
    if source and source != "openrouter_credits":
        limit, resets = meta.get("limit_usd"), meta.get("resets_at")
        return ("OpenRouter's spending limit" + (f" of ${limit}" if limit is not None else "") + " is reached"
                + (f"; it opens again at {resets}" if resets else ""))
    if source or ((status or error.get("code")) == 402 and not retry_after):
        return "OpenRouter's balance does not cover this call"
    return None


def request(method: str, path: str, body: dict | None = None, timeout: float = 120.0) -> dict:
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json", **APP_HEADERS}
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # never echo headers (they carry the key)
        detail = exc.read().decode("utf-8", "replace")
        final = limit_reached(exc.code, detail, (exc.headers or {}).get("Retry-After"))
        if final:
            raise LimitReached(f"openrouter: {final}. Do not try again; ask the operator. [HTTP {exc.code}]") from None
        sys.exit(f"openrouter: HTTP {exc.code} on {path}: {detail[:800]}")
    except urllib.error.URLError as exc:
        sys.exit(f"openrouter: network error on {path}: {exc.reason}")


def chat(model: str, prompt: str, system: str | None = None, max_tokens: int = 2048,
         temperature: float | None = None, extra: dict | None = None) -> dict:
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    body: dict = {"model": model, "messages": messages, "max_tokens": max_tokens,
                  "usage": {"include": True}}
    if temperature is not None:
        body["temperature"] = temperature
    if extra:
        body.update(extra)  # e.g. {"reasoning": {"effort": "low"}} for reasoning models
    body["provider"] = {**(body.get("provider") or {}), **who_may_answer(str(body["model"]))}
    t0 = time.monotonic()
    out = request("POST", "/chat/completions", body)
    if out.get("error"):                        # an error can also arrive with HTTP 200
        final = limit_reached(None, out)
        raise (LimitReached(f"openrouter: {final}. Do not try again; ask the operator.") if final
               else SystemExit(f"openrouter: {str(out['error'])[:800]}"))
    out["_latency_s"] = round(time.monotonic() - t0, 2)
    return out


def cost_of(completion: dict) -> str:
    cost = (completion.get("usage") or {}).get("cost")
    return "cost not reported" if cost is None else f"cost ${float(cost):.6f}"


def text_of(completion: dict) -> str:
    choices = completion.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):  # some providers return content parts
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="openrouter")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("models"); m.add_argument("--filter", default=""); m.add_argument("--limit", type=int, default=40)
    c = sub.add_parser("chat"); c.add_argument("--model", required=True)
    g = c.add_mutually_exclusive_group(required=True); g.add_argument("--prompt"); g.add_argument("--file")
    c.add_argument("--system"); c.add_argument("--max-tokens", type=int, default=2048)
    c.add_argument("--temperature", type=float); c.add_argument("--json", action="store_true")
    sub.add_parser("smoke")
    a = ap.parse_args(argv)

    if a.cmd == "models":
        rows = request("GET", "/models").get("data", [])
        rows = [r for r in rows if a.filter.lower() in r.get("id", "").lower()]
        for r in sorted(rows, key=lambda r: r.get("id", ""))[: a.limit]:
            p = r.get("pricing") or {}
            print(f"{r.get('id'):50s} ctx={r.get('context_length')}  $/M in={float(p.get('prompt') or 0)*1e6:.2f} out={float(p.get('completion') or 0)*1e6:.2f}")
        print(f"{len(rows)} models matched")
        return 0
    if a.cmd == "chat":
        prompt = a.prompt if a.prompt is not None else open(a.file, encoding="utf-8").read()
        out = chat(a.model, prompt, a.system, a.max_tokens, a.temperature)
        if a.json:
            print(json.dumps(out, indent=1))
        else:
            print(text_of(out))
            u = out.get("usage") or {}
            print(f"\n[{out.get('model')} · {out['_latency_s']}s · tokens in={u.get('prompt_tokens')} out={u.get('completion_tokens')} · {cost_of(out)}]", file=sys.stderr)
        return 0
    if a.cmd == "smoke":
        out = chat(SMOKE_MODEL, "Reply with the single word: ready", max_tokens=8, temperature=0)
        u = out.get("usage") or {}
        print(f"openrouter ok · model={out.get('model')} · reply={text_of(out).strip()!r} · {out['_latency_s']}s · tokens in={u.get('prompt_tokens')} out={u.get('completion_tokens')} · {cost_of(out)}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
