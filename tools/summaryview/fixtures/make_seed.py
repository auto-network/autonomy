"""Render a sequence of overview revisions with real renderers and save the
rows as the mock dashboard's seed (and a small eval corpus).

    python3 -m tools.summaryview.fixtures.make_seed \
        --session auto-1222-155510 --out tools/summaryview/fixtures/mock_seed.json

Uses OPENROUTER_API_KEY from the environment. Overviews are the numbered
markdown files in fixtures/overviews/, applied in order.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from tools.summaryview import pipeline
from tools.summaryview.renderers import EchoRenderer, LLMRenderer

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default="auto-1222-155510")
    ap.add_argument("--org", default="autonomy")
    ap.add_argument("--keyframe-model", default="anthropic/claude-sonnet-5.6")
    ap.add_argument("--delta-model", default="anthropic/claude-haiku-5.5")
    ap.add_argument("--echo", action="store_true", help="model-free (EchoRenderer)")
    ap.add_argument("--out", default=str(HERE / "mock_seed.json"))
    args = ap.parse_args()
    if args.echo:
        kf = dl = EchoRenderer()
    else:
        key = lambda: os.environ.get("OPENROUTER_API_KEY")  # noqa: E731
        kf = LLMRenderer(model=args.keyframe_model, api_key=key)
        dl = LLMRenderer(model=args.delta_model, api_key=key)
    revisions, generations = [], []
    prev = None
    for i, path in enumerate(sorted((HERE / "overviews").glob("*.md")), start=1):
        md = path.read_text()
        revisions.append({"session": args.session, "rev": i, "markdown": md, "sha": pipeline.sha(md),
                          "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "coalesced": 1})
        rows = pipeline.generate(session=args.session, new_markdown=md, overview_rev=i, prev=prev,
                                 keyframe=kf, delta=dl)
        for row in rows:
            row["gen"] = len(generations) + 1
            row["cost_usd"] = float(row.get("cost_usd") or 0.0)
            row["ops"] = row.get("ops") or {}
            generations.append(row)
            print(f"rev {i} gen {row['gen']} {row['mode']:<8} {row['outcome']:<9} {row['model']:<32} "
                  f"{row['latency_ms']:>6}ms ${row['cost_usd']:.4f} ops={row['ops']} lint={row['lint']['ok']} "
                  f"{row['error'][:80]}")
        shown = next((r for r in reversed(rows) if r["outcome"] == "ok"), None)
        if shown:
            prev = pipeline.Previous(gen=shown["gen"], html=shown["output"]["html"], markdown=md,
                                     overview_rev=i, kit_version=shown["kit_version"],
                                     primer_version=shown["primer_version"],
                                     deltas_since_keyframe=shown["deltas_since_keyframe"])
    Path(args.out).write_text(json.dumps({"sessions": [{"org": args.org, "session": args.session,
                                                        "revisions": revisions,
                                                        "generations": generations}]}, indent=1))
    print("wrote", args.out)


if __name__ == "__main__":
    main()
