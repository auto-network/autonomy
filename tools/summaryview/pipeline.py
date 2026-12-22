"""One generation: decide keyframe or delta, run the renderer, check, record.

Storage-free on purpose: the dashboard plugin supplies the previous state and
stores the rows this returns; the eval harness calls the same functions on
recorded rows. Each returned row is a complete dataset record (inputs,
output, model, mode, latency, tokens, cost, lint) with secrets redacted.

Keyframe/delta scheme (the operator's design):

* a stronger model renders a full page — a keyframe — the first time, every
  ``keyframe_every`` generations, after a kit or primer change, and when the
  overview changed so much that a delta would be a rewrite anyway;
* a faster model applies deltas in between, as id-addressed operations on the
  previous page;
* a delta that drifts — an operation misses its target, the result fails the
  vocabulary lint, or the page loses its root — is recorded as ``escalated``
  and a keyframe is rendered in its place, so drift never reaches the screen.
"""
from __future__ import annotations

import difflib
import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from tools.summaryview import kit, vocabulary
from tools.summaryview.contract import CONTRACT, RenderError, RenderRequest, RenderResult, Renderer, SpendLimitReached
from tools.summaryview.redact import redact

MAX_MARKDOWN = 16_000
MAX_PAGE = 60_000
MAX_RAW = 80_000


@dataclass
class Policy:
    keyframe_every: int = 10          # N: a keyframe at least every N generations
    rewrite_ratio: float = 0.6        # changed fraction above which a delta is pointless


@dataclass
class Previous:
    """The last shown generation for a session."""
    gen: int
    html: str
    markdown: str
    overview_rev: int
    kit_version: str
    primer_version: str
    deltas_since_keyframe: int


def sha(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


def unified_diff(a: str, b: str) -> str:
    return "".join(difflib.unified_diff(
        (a or "").splitlines(keepends=True), (b or "").splitlines(keepends=True),
        fromfile="previous", tofile="new", n=1))


def change_ratio(a: str, b: str) -> float:
    return 1.0 - difflib.SequenceMatcher(None, a or "", b or "", autojunk=False).ratio()


def choose_mode(prev: Previous | None, new_markdown: str, policy: Policy) -> tuple[str, str]:
    if prev is None or not prev.html:
        return "keyframe", "first render"
    if prev.kit_version != kit.kit_version() or prev.primer_version != kit.primer_version():
        return "keyframe", "kit or primer changed"
    if prev.deltas_since_keyframe + 1 >= max(1, policy.keyframe_every):
        return "keyframe", f"every {policy.keyframe_every} generations"
    ratio = change_ratio(prev.markdown, new_markdown)
    if ratio > policy.rewrite_ratio:
        return "keyframe", f"overview changed {int(ratio * 100)}%"
    return "delta", "incremental change"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _request(mode: str, session: str, new_md: str, prev: Previous | None) -> RenderRequest:
    req = RenderRequest(mode=mode, new_markdown=new_md, kit_version=kit.kit_version(),
                        primer_version=kit.primer_version(), primer=kit.primer(), session=session)
    if mode == "delta" and prev is not None:
        req.prev_markdown = prev.markdown
        req.diff = unified_diff(prev.markdown, new_md)
        req.prev_html = prev.html
    return req


def _base_row(req: RenderRequest, reason: str, prev: Previous | None, overview_rev: int,
              session: str) -> dict[str, Any]:
    delta = req.mode == "delta"
    return {
        "session": session,
        "at": _now(),
        "contract": CONTRACT,
        "mode": req.mode,
        "reason": reason,
        "kit_version": req.kit_version,
        "primer_version": req.primer_version,
        "overview_rev": overview_rev,
        "base_gen": prev.gen if (prev and delta) else 0,
        "base_rev": prev.overview_rev if (prev and delta) else 0,
        "input_hashes": {
            "new_markdown": sha(req.new_markdown),
            "prev_markdown": sha(req.prev_markdown) if delta else "",
            "prev_html": sha(req.prev_html) if delta else "",
            "primer": sha(req.primer),
            "kit": req.kit_version,
        },
        "inputs": {
            "new_markdown": redact(req.new_markdown)[:MAX_MARKDOWN],
            "prev_markdown": redact(req.prev_markdown)[:MAX_MARKDOWN] if delta else "",
            "diff": redact(req.diff)[:MAX_MARKDOWN] if delta else "",
            "prev_html": req.prev_html[:MAX_PAGE] if delta else "",
        },
        "feedback": [],
    }


def _finish(row: dict, result: RenderResult | None, html: str, lint: vocabulary.Lint | None,
            ops: vocabulary.OpResult | None, outcome: str, error: str = "") -> dict:
    row.update({
        "renderer": result.renderer if result else "",
        "model": result.model if result else "",
        "provider": result.provider if result else "",
        "latency_ms": result.latency_ms if result else 0,
        "usage": ({"input_tokens": result.usage.input_tokens, "output_tokens": result.usage.output_tokens,
                   "cached_tokens": result.usage.cached_tokens} if result else {}),
        "cost_usd": result.cost_usd if result else None,
        "output": {"raw": redact(result.output)[:MAX_RAW] if result else "",
                   "html": html[:MAX_PAGE], "html_sha": sha(html) if html else ""},
        "lint": lint.as_dict() if lint else {"ok": False, "violations": [], "count": 0},
        "ops": ops.as_dict() if ops else None,
        "outcome": outcome,
        "error": error[:500],
    })
    return row


def _has_page(html: str) -> bool:
    root = vocabulary.parse(html)
    return any(c.tag == "k-page" for c in root.children)


def run_keyframe(renderer: Renderer, req: RenderRequest, row: dict) -> dict:
    t0 = time.monotonic()
    try:
        result = renderer.render(req)
    except RenderError as exc:
        return _finish(row, None, "", None, None, "error", str(exc))
    except Exception as exc:  # noqa: BLE001 — a renderer bug is a recorded failure, not a crash
        return _finish(row, None, "", None, None, "error", f"{type(exc).__name__}: {exc}")
    if not result.latency_ms:
        result.latency_ms = int((time.monotonic() - t0) * 1000)
    html, lint = vocabulary.sanitize(redact(result.output))
    if not _has_page(html):
        return _finish(row, result, "", lint, None, "rejected", "no <k-page> in output")
    if len(html) > MAX_PAGE:
        return _finish(row, result, "", lint, None, "rejected", f"page larger than {MAX_PAGE} bytes")
    return _finish(row, result, html, lint, None, "ok")


def run_delta(renderer: Renderer, req: RenderRequest, row: dict) -> dict:
    try:
        result = renderer.render(req)
    except SpendLimitReached:
        raise
    except RenderError as exc:
        return _finish(row, None, "", None, None, "error", str(exc))
    except Exception as exc:  # noqa: BLE001
        return _finish(row, None, "", None, None, "error", f"{type(exc).__name__}: {exc}")
    ops = vocabulary.parse_ops(redact(result.output))
    if "<k-ops" not in result.output:
        return _finish(row, result, "", None, None, "drift", "reply has no <k-ops>")
    patched, op_res = vocabulary.apply_ops(req.prev_html, ops)
    html, lint = vocabulary.sanitize(patched)
    if op_res.failed:
        return _finish(row, result, "", lint, op_res, "drift", "; ".join(op_res.failed)[:500])
    if not _has_page(html) or not lint.ok:
        return _finish(row, result, "", lint, op_res, "drift", "patched page fails the vocabulary lint")
    if len(html) > MAX_PAGE:
        return _finish(row, result, "", lint, op_res, "drift", f"page larger than {MAX_PAGE} bytes")
    return _finish(row, result, html, lint, op_res, "ok")


def generate(*, session: str, new_markdown: str, overview_rev: int, prev: Previous | None,
             keyframe: Renderer, delta: Renderer, policy: Policy | None = None,
             force_mode: str | None = None) -> list[dict]:
    """Render one overview revision. Returns the dataset rows produced, in
    order: one row normally, two when a delta escalated to a keyframe. The
    last row with outcome ``ok`` (if any) is the page to show; each row's
    ``deltas_since_keyframe`` is set for the next call."""
    policy = policy or Policy()
    if force_mode in ("keyframe", "delta") and (force_mode == "keyframe" or prev is not None):
        mode, reason = force_mode, "forced"
    else:
        mode, reason = choose_mode(prev, new_markdown, policy)
    rows: list[dict] = []
    if mode == "delta":
        req = _request("delta", session, new_markdown, prev)
        base = _base_row(req, reason, prev, overview_rev, session)
        try:
            row = run_delta(delta, req, base)
        except SpendLimitReached as exc:        # a keyframe would be refused as well
            return [{**_finish(base, None, "", None, None, "error", str(exc)),
                     "deltas_since_keyframe": prev.deltas_since_keyframe if prev else 0}]
        row["deltas_since_keyframe"] = (prev.deltas_since_keyframe + 1) if prev else 0
        rows.append(row)
        if row["outcome"] == "ok":
            return rows
        row["outcome"] = "escalated" if row["outcome"] in ("drift", "error") else row["outcome"]
        reason = f"delta {row['error'][:80] or 'failed'}; keyframe instead"
    req = _request("keyframe", session, new_markdown, prev)
    row = run_keyframe(keyframe, req, _base_row(req, reason, prev, overview_rev, session))
    row["deltas_since_keyframe"] = 0
    rows.append(row)
    return rows
