"""Approach B generations: keyframe = full spec, delta = id-addressed spec ops.

Same policy as the markup pipeline (pipeline.choose_mode: first render, every
N, kit/primer change, large change), the same drift rule (an op that misses
its target, a spec that fails validation → recorded ``escalated`` and a
keyframe drawn instead), plus the faithfulness check on every result. Rows
have the same shape as markup rows, with ``representation: "spec"`` and the
spec in ``output.spec``; ``output.html`` is the deterministic rendering, so
the viewer and the eval harness treat both representations alike.
"""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

from tools.summaryview import catalog, faithfulness, kit, pipeline, templates
from tools.summaryview.contract import RenderError, RenderRequest, Renderer
from tools.summaryview.redact import redact

KIT_DIR = Path(kit.__file__).resolve().parent
SPEC_OPS = ("header", "replace", "remove", "insert_after", "append", "prepend")


def mapper_primer() -> str:
    return (KIT_DIR / "mapper_primer.md").read_text().replace(
        "{CATALOG}", catalog.describe() + "\n\nIcons: " + ", ".join(catalog.ICONS))


def mapper_primer_version() -> str:
    return "mapper-" + pipeline.sha(mapper_primer())[:12]


def apply_ops(spec: dict, ops: list[Any]) -> tuple[dict, dict]:
    """Apply spec ops; returns (new spec, {"applied": n, "failed": [...]})."""
    spec = copy.deepcopy(spec)
    applied, failed = 0, []

    def locate(eid):
        for v in spec["views"]:
            for i, e in enumerate(v["elements"]):
                if e.get("id") == eid:
                    return v, i
        return None, -1

    def view_named(label):
        for v in spec["views"]:
            if v["label"].lower() == str(label).lower():
                return v
        if len(spec["views"]) >= 3:
            return None
        v = {"label": str(label)[:20], "elements": []}
        spec["views"].append(v)
        return v

    for op in ops if isinstance(ops, list) else []:
        kind = op.get("op") if isinstance(op, dict) else None
        if kind not in SPEC_OPS:
            failed.append(f"unknown op {kind!r}")
            continue
        if kind == "header":
            if isinstance(op.get("header"), dict):
                spec["header"] = op["header"]
                applied += 1
            else:
                failed.append("header op without header")
            continue
        el = op.get("element")
        if kind in ("replace", "insert_after", "append", "prepend") and not isinstance(el, dict):
            failed.append(f"{kind}: no element")
            continue
        if kind in ("append", "prepend"):
            view = view_named(op.get("view") or "Active")
            if view is None:
                failed.append(f"{kind}: no room for view {op.get('view')!r}")
                continue
            view["elements"].insert(0 if kind == "prepend" else len(view["elements"]), el)
            applied += 1
            continue
        view, i = locate(op.get("id"))
        if view is None:
            failed.append(f"{kind}: no element with id {op.get('id')!r}")
            continue
        if kind == "remove":
            view["elements"].pop(i)
        elif kind == "replace":
            view["elements"][i] = el
        else:
            view["elements"].insert(i + 1, el)
        applied += 1
    spec["views"] = [v for v in spec["views"] if v["elements"]] or spec["views"][:1]
    return spec, {"applied": applied, "failed": failed}


def _request(mode: str, session: str, md: str, prev: "SpecPrevious | None") -> RenderRequest:
    req = RenderRequest(mode=mode, new_markdown=md, kit_version=kit.kit_version(),
                        primer_version=mapper_primer_version(), primer=mapper_primer(),
                        session=session, representation="spec")
    if mode == "delta" and prev is not None:
        req.prev_markdown = prev.markdown
        req.diff = pipeline.unified_diff(prev.markdown, md)
        req.prev_spec = json.dumps(prev.spec, ensure_ascii=False)
    return req


class SpecPrevious(pipeline.Previous):
    def __init__(self, *, spec: dict, **kw):
        super().__init__(**kw)
        self.spec = spec


def _row(req: RenderRequest, reason: str, prev, rev: int, session: str) -> dict:
    row = pipeline._base_row(req, reason, prev, rev, session)
    row["representation"] = "spec"
    row["catalog_version"] = catalog.catalog_version()
    if req.mode == "delta":
        row["inputs"]["prev_spec"] = req.prev_spec
    return row


def _finish(row, result, spec, violations, faith, ops, outcome, error=""):
    html = templates.render(spec) if spec else ""
    pipeline._finish(row, result, html, None, None, outcome, error)
    row["output"]["spec"] = spec
    row["lint"] = {"ok": not violations, "violations": violations[:50], "count": len(violations)}
    row["faithfulness"] = {"ok": not faith, "violations": faith[:50], "count": len(faith)}
    row["ops"] = ops or {}
    return row


def _call(renderer: Renderer, req: RenderRequest):
    try:
        return renderer.render(req), None
    except RenderError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def run_keyframe(renderer: Renderer, req: RenderRequest, row: dict) -> dict:
    t0 = time.monotonic()
    result, err = _call(renderer, req)
    if err:
        return _finish(row, None, None, [], [], None, "error", err)
    result.latency_ms = result.latency_ms or int((time.monotonic() - t0) * 1000)
    try:
        raw = catalog.parse_json(redact(result.output))
    except ValueError as exc:
        return _finish(row, result, None, [], [], None, "rejected", f"unparseable spec: {exc}")
    spec, violations = catalog.validate(raw)
    spec, faith = faithfulness.check(spec, req.new_markdown)
    if not any(v["elements"] for v in spec["views"]):
        return _finish(row, result, None, violations, faith, None, "rejected", "spec has no elements")
    return _finish(row, result, spec, violations, faith, None, "ok")


def run_delta(renderer: Renderer, req: RenderRequest, row: dict, prev_spec: dict) -> dict:
    result, err = _call(renderer, req)
    if err:
        return _finish(row, None, None, [], [], None, "error", err)
    try:
        raw = catalog.parse_json(redact(result.output))
    except ValueError as exc:
        return _finish(row, result, None, [], [], None, "drift", f"unparseable ops: {exc}")
    patched, ops = apply_ops(prev_spec, raw.get("ops", []) if isinstance(raw, dict) else [])
    spec, violations = catalog.validate(patched)
    spec, faith = faithfulness.check(spec, req.new_markdown)
    if ops["failed"]:
        return _finish(row, result, None, violations, faith, ops, "drift", "; ".join(ops["failed"])[:500])
    if violations:
        return _finish(row, result, None, violations, faith, ops, "drift", "patched spec fails the catalog")
    if faith:
        # A delta that leaves ungrounded content (in practice: stale items the
        # new overview dropped) is drift; a fresh keyframe replaces it.
        return _finish(row, result, None, violations, faith, ops, "drift", "patched spec fails faithfulness")
    return _finish(row, result, spec, violations, faith, ops, "ok")


def generate(*, session: str, new_markdown: str, overview_rev: int, prev: SpecPrevious | None,
             keyframe: Renderer, delta: Renderer, policy: pipeline.Policy | None = None,
             force_mode: str | None = None) -> list[dict]:
    policy = policy or pipeline.Policy()
    if force_mode in ("keyframe", "delta") and (force_mode == "keyframe" or prev is not None):
        mode, reason = force_mode, "forced"
    elif prev is not None and prev.primer_version != mapper_primer_version():
        mode, reason = "keyframe", "catalog or mapper primer changed"
    else:
        # choose_mode compares the markup primer; for B the mapper primer is checked above.
        p = copy.copy(prev)
        if p is not None:
            p.primer_version = kit.primer_version()
        mode, reason = pipeline.choose_mode(p, new_markdown, policy)
        if prev is not None and not prev.html:
            mode, reason = "keyframe", "first render"
    rows: list[dict] = []
    if mode == "delta":
        req = _request("delta", session, new_markdown, prev)
        row = run_delta(delta, req, _row(req, reason, prev, overview_rev, session), prev.spec)
        row["deltas_since_keyframe"] = prev.deltas_since_keyframe + 1
        rows.append(row)
        if row["outcome"] == "ok":
            return rows
        row["outcome"] = "escalated"
        reason = f"delta {row['error'][:80] or 'failed'}; keyframe instead"
    req = _request("keyframe", session, new_markdown, prev)
    row = run_keyframe(keyframe, req, _row(req, reason, prev, overview_rev, session))
    row["deltas_since_keyframe"] = 0
    rows.append(row)
    return rows


def previous_from(row: dict, gen: int, markdown: str, rev: int) -> SpecPrevious:
    return SpecPrevious(spec=row["output"]["spec"], gen=gen, html=row["output"]["html"], markdown=markdown,
                        overview_rev=rev, kit_version=row["kit_version"], primer_version=row["primer_version"],
                        deltas_since_keyframe=row["deltas_since_keyframe"])
