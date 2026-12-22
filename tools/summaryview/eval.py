"""Compare summary renderers on recorded generations.

Every generation the librarian makes is a dataset row (inputs, output, model,
mode, latency, tokens, cost, lint, operator feedback). This replays those
rows' inputs through one or more renderers and scores each output, so a new
renderer — a cheaper model, a local model on the 5080, a purpose-built one —
can be judged against what is running now before it replaces it.

    python3 -m tools.summaryview.eval CORPUS --renderer recorded \
        --renderer llm:anthropic/claude-haiku-5.5 --renderer echo \
        --out /workspace/output/summary-eval

CORPUS is a JSON file: a list of generation rows, or the mock-seed shape
({"sessions": [{"generations": [...]}]}), or the dashboard's
/api/summary/session/<name>/generation/<gen> rows saved one per line (.jsonl).

Renderer specs:
  recorded                      the row's own stored output (the baseline)
  echo                          model-free structural renderer (the floor)
  llm:<model>[@<base url>]      OpenAI-compatible endpoint (default OpenRouter,
                                key from OPENROUTER_API_KEY)
  contract:<url>                a renderer speaking summary-render/1 over HTTP

Scores per row and renderer (all computed, no judge model):
  ok          the output became a shown page (delta applied without drift,
              page passes the vocabulary lint)
  lint        vocabulary violations before sanitizing
  coverage    share of the overview's content words that appear on the page
  novelty     share of the page's content words absent from the overview
              (an invention proxy: high = the renderer added words)
  id_keep     delta only: share of the previous page's ids still present
  agreement   text similarity to the recorded output (1.0 for recorded)
  latency_ms, tokens in/out, cost_usd
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import statistics
from html import escape
from pathlib import Path

from tools.summaryview import kit, pipeline, vocabulary
from tools.summaryview.contract import RenderRequest, RenderResult, Usage
from tools.summaryview.renderers import EchoRenderer, HttpRenderer, LLMRenderer

WORD = re.compile(r"[A-Za-z][A-Za-z0-9'’-]{3,}")
STOP = {"this", "that", "with", "from", "have", "will", "into", "they", "them", "then", "than", "when",
        "what", "which", "where", "your", "only", "also", "each", "were", "been", "being", "does", "done",
        "next", "now", "status", "working", "options", "default"}


def words(text: str) -> set[str]:
    return {w.lower() for w in WORD.findall(text or "")} - STOP


def page_text(html: str) -> str:
    root = vocabulary.parse(html)
    parts: list[str] = []
    for n in root.iter():
        if n.tag is None:
            parts.append(n.text)
        elif n.tag and n.attrs:
            parts.extend(v for k, v in n.attrs.items() if k in ("title", "label", "value"))
    return " ".join(parts)


def load_corpus(path: str) -> list[dict]:
    p = Path(path)
    text = p.read_text()
    if p.suffix == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    data = json.loads(text)
    if isinstance(data, list):
        return data
    rows: list[dict] = []
    for s in data.get("sessions", []):
        rows.extend(s.get("generations", []))
    return rows


class RecordedRenderer:
    id = "recorded"

    def __init__(self) -> None:
        self.row: dict = {}

    def render(self, req: RenderRequest) -> RenderResult:
        r = self.row
        u = r.get("usage") or {}
        return RenderResult(output=(r.get("output") or {}).get("raw") or "", renderer="recorded",
                            model=r.get("model") or "", provider=r.get("provider") or "",
                            latency_ms=int(r.get("latency_ms") or 0),
                            usage=Usage(int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0),
                                        int(u.get("cached_tokens") or 0)),
                            cost_usd=r.get("cost_usd"))


def make_renderer(spec: str):
    if spec == "recorded":
        return RecordedRenderer()
    if spec == "echo":
        return EchoRenderer()
    if spec.startswith("contract:"):
        return HttpRenderer(spec[len("contract:"):])
    if spec.startswith("llm:"):
        rest = spec[4:]
        model, _, base = rest.partition("@")
        key = lambda: os.environ.get("OPENROUTER_API_KEY")  # noqa: E731
        return LLMRenderer(model=model, endpoint=base or "https://openrouter.ai/api/v1", api_key=key)
    raise SystemExit(f"unknown renderer spec {spec!r}")


def request_for(row: dict) -> RenderRequest:
    inp = row.get("inputs") or {}
    return RenderRequest(mode=row.get("mode") or "keyframe", new_markdown=inp.get("new_markdown") or "",
                         prev_markdown=inp.get("prev_markdown") or "", diff=inp.get("diff") or "",
                         prev_html=inp.get("prev_html") or "", kit_version=kit.kit_version(),
                         primer_version=kit.primer_version(), primer=kit.primer(),
                         session=row.get("session") or "")


def score(row: dict, req: RenderRequest, renderer) -> dict:
    if isinstance(renderer, RecordedRenderer):
        renderer.row = row
    base = {"session": req.session, "rev": req.mode}
    if req.mode == "delta":
        out = pipeline.run_delta(renderer, req, dict(base))
    else:
        out = pipeline.run_keyframe(renderer, req, dict(base))
    raw = out["output"]["raw"]
    html = out["output"]["html"]
    _, raw_lint = vocabulary.sanitize(raw if req.mode == "keyframe" else
                                      vocabulary.apply_ops(req.prev_html, vocabulary.parse_ops(raw))[0])
    md_words, page_words = words(req.new_markdown), words(page_text(html))
    recorded_html = (row.get("output") or {}).get("html") or ""
    res = {
        "ok": out["outcome"] == "ok",
        "outcome": out["outcome"],
        "error": out.get("error", ""),
        "lint": raw_lint.dropped,
        "coverage": round(len(md_words & page_words) / len(md_words), 3) if md_words and html else 0.0,
        "novelty": round(len(page_words - md_words) / len(page_words), 3) if page_words else 0.0,
        "agreement": round(difflib.SequenceMatcher(None, page_text(html), page_text(recorded_html)).ratio(), 3)
        if html and recorded_html else 0.0,
        "latency_ms": out["latency_ms"],
        "tokens_in": (out.get("usage") or {}).get("input_tokens", 0),
        "tokens_out": (out.get("usage") or {}).get("output_tokens", 0),
        "cost_usd": float(out.get("cost_usd") or 0.0),
        "html": html,
    }
    if req.mode == "delta":
        before = set(vocabulary.element_ids(req.prev_html))
        after = set(vocabulary.element_ids(html)) if html else set()
        res["id_keep"] = round(len(before & after) / len(before), 3) if before else 1.0
    return res


def summarize(results: list[dict]) -> dict:
    def mean(key):
        vals = [r[key] for r in results if isinstance(r.get(key), (int, float))]
        return round(statistics.mean(vals), 4) if vals else None
    return {"rows": len(results), "ok_rate": mean("ok"), "lint": mean("lint"), "coverage": mean("coverage"),
            "novelty": mean("novelty"), "agreement": mean("agreement"), "id_keep": mean("id_keep"),
            "latency_ms": mean("latency_ms"), "cost_usd_total": round(sum(r["cost_usd"] for r in results), 6)}


def report_html(table: dict[str, dict], per_row: list[dict], specs: list[str]) -> str:
    cols = ["rows", "ok_rate", "lint", "coverage", "novelty", "agreement", "id_keep", "latency_ms", "cost_usd_total"]
    head = "".join(f"<th>{c}</th>" for c in ["renderer", *cols])
    body = "".join("<tr><td>" + escape(s) + "</td>" + "".join(f"<td>{table[s].get(c)}</td>" for c in cols) + "</tr>"
                   for s in specs)
    frames = []
    for item in per_row:
        cells = []
        for s in specs:
            r = item["results"][s]
            doc = kit.document(r["html"]) if r["html"] else "<p style='color:#999;font:13px sans-serif'>no page</p>"
            cells.append(f"<div class=cell><div class=cap>{escape(s)} · {r['outcome']} · cov {r['coverage']} · "
                         f"nov {r['novelty']} · {r['latency_ms']}ms</div><iframe sandbox='allow-scripts' "
                         f"srcdoc=\"{escape(doc, quote=True)}\"></iframe></div>")
        frames.append(f"<h3>{escape(item['label'])}</h3><div class=row>{''.join(cells)}</div>")
    return ("<!doctype html><meta charset=utf-8><title>Summary renderer eval</title><style>"
            "body{background:#0b0f17;color:#e5e7eb;font:14px system-ui;padding:16px}table{border-collapse:collapse}"
            "td,th{border:1px solid #374151;padding:4px 8px;text-align:right}td:first-child{text-align:left}"
            ".row{display:flex;gap:12px;overflow-x:auto}.cell{flex:none;width:390px}.cap{font-size:12px;color:#9ca3af;"
            "margin:4px 0}iframe{width:390px;height:700px;border:1px solid #374151;border-radius:8px;background:#111827}"
            "</style><h1>Summary renderer eval</h1><table><tr>" + head + "</tr>" + body + "</table>" + "".join(frames))


def main(argv: list[str] | None = None) -> dict:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("corpus")
    ap.add_argument("--renderer", action="append", dest="renderers")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    specs = args.renderers or ["recorded", "echo"]
    rows = [r for r in load_corpus(args.corpus) if (r.get("inputs") or {}).get("new_markdown")]
    if args.limit:
        rows = rows[: args.limit]
    renderers = {s: make_renderer(s) for s in specs}
    per_row: list[dict] = []
    for row in rows:
        req = request_for(row)
        label = f"{row.get('session', '')} gen {row.get('gen')} · {req.mode} · rev {row.get('overview_rev')}"
        per_row.append({"label": label, "results": {s: score(row, req, r) for s, r in renderers.items()}})
        print(label, " | ".join(f"{s}: {'ok' if per_row[-1]['results'][s]['ok'] else per_row[-1]['results'][s]['outcome']}"
                                for s in specs))
    table = {s: summarize([p["results"][s] for p in per_row]) for s in specs}
    for s in specs:
        print(f"{s:40} {json.dumps(table[s])}")
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "results.json").write_text(json.dumps(
            {"summary": table, "rows": [{"label": p["label"], "results": {s: {k: v for k, v in r.items() if k != "html"}
                                                                           for s, r in p["results"].items()}}
                                        for p in per_row]}, indent=1))
        (out / "report.html").write_text(report_html(table, per_row, specs))
        print("wrote", out / "results.json", "and", out / "report.html")
    return table


if __name__ == "__main__":
    main()
