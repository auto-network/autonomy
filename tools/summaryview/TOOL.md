# summaryview — session overview → summary page

A session keeps a markdown **overview** of its own state
(`graph overview set FILE`). A librarian renders each revision into a
**summary page** the operator reads instead of the turn transcript: flipped
with the turns on a phone, beside them on a wide screen
(`static/js/components/session-summary.js`). Brief: graph://aca3dd88-50d.

This package is the storage-free core. The dashboard side (Settings, the
render worker, routes, CLI, primer rule) is the `summary` plugin,
`tools/dashboard/plugins/summary/`.

| File | What |
|---|---|
| `contract.py` | The renderer contract `summary-render/1`: `RenderRequest` → `RenderResult`. Any renderer implementing it drops in. |
| `kit/` | The shared design kit: `kit.css` (the one design language), `kit.js` (the only script a page runs), `primer.md` (the common primer = system prompt), `document()` (the sandboxed page + CSP). |
| `vocabulary.py` | The closed element vocabulary; allow-list sanitizer + lint; id-addressed delta operations. |
| `renderers.py` | `LLMRenderer` (OpenAI-compatible: OpenRouter now, llama-server on the 5080 later), `HttpRenderer` (contract over HTTP), `EchoRenderer` (model-free floor). |
| `pipeline.py` | One generation: keyframe or delta, drift → escalate to keyframe, a complete redacted dataset row per attempt. |
| `redact.py` | Secret redaction for overviews and dataset rows. |
| `eval.py` | Replays recorded rows through renderers and scores them (ok rate, lint, coverage, novelty, id stability, agreement, latency, cost) with a side-by-side HTML report. |

## Keyframes and deltas

A stronger model (Sonnet 5.6) draws a full page — a keyframe — first, every
N generations (`keyframe_every`, default 10), after a kit or primer change,
and when the overview changed more than 60%. In between, a faster model
(Haiku 5.5) answers with `<k-ops>`: replace / insert / append / remove,
addressed by element id, applied to the previous page. A delta whose
operation misses, or whose result fails the lint, is recorded `escalated`
and a keyframe is drawn instead, so drift never reaches the screen.

## Containment

Model output is markup only inside the viewer's iframe: `srcdoc`,
`sandbox="allow-scripts"` with no `allow-same-origin` (opaque origin: no
dashboard cookies, storage or DOM), and a CSP admitting only the kit script
by nonce with every fetch, form and frame refused. The sanitizer runs at
generation AND again at read. The frame talks to the viewer only by
postMessage; the viewer honours two messages: open a reference (strict
grammar, same-origin dashboard paths only) and put an answer in the composer
(never sent automatically).

## Usage

```bash
graph overview set /workspace/output/overview.md     # from a session
graph overview log                                   # keyframes, deltas, model, latency, tokens, cost
python3 -m tools.summaryview.eval CORPUS.json --renderer recorded \
    --renderer llm:anthropic/claude-haiku-5.5 --out /workspace/output/eval
python3 -m tools.summaryview.fixtures.make_seed      # re-record the mock seed (real models)
python3 -m tools.summaryview.tests.injection_browser URL   # sandbox injection test (agent-browser)
```

Swap a tier for a local model: set `session.summary.config` →
`delta_endpoint` to the llama-server base URL (`…/v1`) and `delta_model` to
its model name; or `contract:<url>` for a purpose-built renderer that speaks
`summary-render/1`.
