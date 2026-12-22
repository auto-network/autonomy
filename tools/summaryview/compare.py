"""Experiment E1: render one overview three ways, side by side.

  A  kit markup      — a model writes k-* markup (the first slice)
  B  spec+templates  — a model picks catalog elements and fills slots (JSON);
                       templates.py draws it
  C  rules           — rules.py maps typed sections to a spec; no model

    python3 -m tools.summaryview.compare OVERVIEW.md --out DIR [--model M]

Writes DIR/compare.json (spec, markup, cost, latency per approach) and
DIR/{a,b,c}.html (each a complete sandboxed kit document).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from tools.summaryview import catalog, kit, pipeline, rules, templates, vocabulary
from tools.summaryview.contract import RenderRequest
from tools.summaryview.renderers import LLMRenderer

KIT_DIR = Path(kit.__file__).resolve().parent


def mapper_primer() -> str:
    return (KIT_DIR / "mapper_primer.md").read_text().replace("{CATALOG}", catalog.describe()
                                                            + "\n\nIcons: " + ", ".join(catalog.ICONS))


def run_b(md: str, renderer: LLMRenderer) -> dict:
    req = RenderRequest(mode="keyframe", new_markdown=md, kit_version=kit.kit_version(),
                        primer_version="mapper-" + pipeline.sha(mapper_primer())[:12], primer=mapper_primer())
    res = renderer.render(req)
    try:
        raw = catalog.parse_json(res.output)
        spec, violations = catalog.validate(raw)
    except ValueError as exc:
        spec, violations = None, [f"unparseable: {exc}"]
    html = templates.render(spec) if spec else ""
    return {"spec": spec, "violations": violations, "html": html, "model": res.model,
            "latency_ms": res.latency_ms, "usage": vars(res.usage), "cost_usd": res.cost_usd,
            "output_chars": len(res.output)}


def run_a(md: str, renderer: LLMRenderer) -> dict:
    rows = pipeline.generate(session="compare", new_markdown=md, overview_rev=1, prev=None,
                             keyframe=renderer, delta=renderer)
    r = rows[-1]
    return {"html": r["output"]["html"], "violations": r["lint"]["violations"], "model": r["model"],
            "latency_ms": r["latency_ms"], "usage": r["usage"], "cost_usd": r["cost_usd"],
            "output_chars": len(r["output"]["raw"])}


def run_c(md: str) -> dict:
    t0 = time.monotonic()
    spec = rules.to_spec(md)
    html = templates.render(spec)
    return {"spec": spec, "violations": [], "html": html, "model": "rules", "latency_ms":
            int((time.monotonic() - t0) * 1000), "usage": {}, "cost_usd": 0.0, "output_chars": 0}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("overview")
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="anthropic/claude-sonnet-5.6")
    args = ap.parse_args()
    md = Path(args.overview).read_text()
    key = lambda: os.environ.get("OPENROUTER_API_KEY")  # noqa: E731
    llm = LLMRenderer(model=args.model, api_key=key)
    results = {"A": run_a(md, llm), "B": run_b(md, llm), "C": run_c(md)}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for k, r in results.items():
        _, lint = vocabulary.sanitize(r["html"])
        r["page_lint"] = lint.violations
        (out / f"{k.lower()}.html").write_text(kit.document(r["html"]))
        print(f"{k}: {r['model']:<30} {r['latency_ms']:>6} ms  ${float(r['cost_usd'] or 0):.4f}  "
              f"out {r['output_chars']:>5} chars  spec/lint violations {len(r['violations'])}  page lint {len(lint.violations)}")
    (out / "compare.json").write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
