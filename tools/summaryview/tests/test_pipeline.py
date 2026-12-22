import io
import json

from tools.summaryview import kit, pipeline
from tools.summaryview.contract import RenderError, RenderRequest, RenderResult, Usage
from tools.summaryview.renderers import EchoRenderer, HttpRenderer, LLMRenderer, echo_page

MD1 = "# Doing X\n\n## Plan\n- [x] first\n- [ ] second\n"
MD2 = "# Doing X\n\n## Plan\n- [x] first\n- [x] second\n"


class Fixed:
    def __init__(self, output, rid="fixed"):
        self.output, self.id = output, rid
        self.calls = []

    def render(self, req):
        self.calls.append(req)
        if isinstance(self.output, Exception):
            raise self.output
        return RenderResult(output=self.output, renderer=self.id, model=self.id, latency_ms=5,
                            usage=Usage(10, 20), cost_usd=0.001)


def prev_of(row, md, deltas=0):
    return pipeline.Previous(gen=1, html=row["output"]["html"], markdown=md, overview_rev=1,
                             kit_version=kit.kit_version(), primer_version=kit.primer_version(),
                             deltas_since_keyframe=deltas)


def test_choose_mode_rules():
    pol = pipeline.Policy(keyframe_every=3)
    assert pipeline.choose_mode(None, MD1, pol)[0] == "keyframe"
    p = pipeline.Previous(1, "<k-page></k-page>", MD1, 1, kit.kit_version(), kit.primer_version(), 0)
    assert pipeline.choose_mode(p, MD2, pol) == ("delta", "incremental change")
    p.deltas_since_keyframe = 2
    assert pipeline.choose_mode(p, MD2, pol)[0] == "keyframe"
    p.deltas_since_keyframe = 0
    p.kit_version = "kit-old"
    assert pipeline.choose_mode(p, MD2, pol)[1] == "kit or primer changed"
    p.kit_version = kit.kit_version()
    assert pipeline.choose_mode(p, "# Something else entirely\nnew words throughout", pol)[0] == "keyframe"


def test_keyframe_then_delta_with_echo():
    e = EchoRenderer()
    rows = pipeline.generate(session="s", new_markdown=MD1, overview_rev=1, prev=None, keyframe=e, delta=e)
    assert [r["mode"] for r in rows] == ["keyframe"] and rows[0]["outcome"] == "ok"
    assert rows[0]["lint"]["ok"] and rows[0]["contract"] == "summary-render/1"
    rows2 = pipeline.generate(session="s", new_markdown=MD2, overview_rev=2, prev=prev_of(rows[0], MD1),
                              keyframe=e, delta=e)
    assert rows2[0]["mode"] == "delta" and rows2[0]["outcome"] == "ok", rows2[0]["error"]
    assert rows2[0]["deltas_since_keyframe"] == 1 and rows2[0]["base_gen"] == 1
    assert 'state="done">second' in rows2[0]["output"]["html"]
    assert rows2[0]["inputs"]["diff"].startswith("--- previous")


def test_drifting_delta_escalates_to_keyframe():
    e = EchoRenderer()
    first = pipeline.generate(session="s", new_markdown=MD1, overview_rev=1, prev=None, keyframe=e, delta=e)[0]
    bad = Fixed('<k-ops><k-op do="replace" target="no-such-id"><k-card id="x">x</k-card></k-op></k-ops>')
    rows = pipeline.generate(session="s", new_markdown=MD2, overview_rev=2, prev=prev_of(first, MD1),
                             keyframe=e, delta=bad)
    assert [(r["mode"], r["outcome"]) for r in rows] == [("delta", "escalated"), ("keyframe", "ok")]
    assert "no element with id" in rows[0]["error"] and rows[1]["deltas_since_keyframe"] == 0


def test_renderer_error_and_rejection_are_recorded():
    rows = pipeline.generate(session="s", new_markdown=MD1, overview_rev=1, prev=None,
                             keyframe=Fixed(RenderError("quota")), delta=Fixed(""))
    assert rows[0]["outcome"] == "error" and "quota" in rows[0]["error"] and not rows[0]["output"]["html"]
    rows = pipeline.generate(session="s", new_markdown=MD1, overview_rev=1, prev=None,
                             keyframe=Fixed("<p>no page root</p>"), delta=Fixed(""))
    assert rows[0]["outcome"] == "rejected"


def test_hostile_renderer_output_never_reaches_the_page():
    hostile = Fixed('<k-page><k-header id="h"><k-title>t</k-title></k-header><script>steal()</script>'
                    '<k-card id="c" onclick="x()">sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAAAA</k-card></k-page>')
    row = pipeline.generate(session="s", new_markdown=MD1, overview_rev=1, prev=None, keyframe=hostile,
                            delta=hostile)[0]
    html = row["output"]["html"]
    assert row["outcome"] == "ok" and not row["lint"]["ok"]
    assert "steal" not in html and "onclick" not in html and "sk-ant" not in html and "[redacted]" in html
    assert "sk-ant" not in row["output"]["raw"]


def test_dataset_row_redacts_inputs():
    md = MD1 + "\n- token: ghp_abcdefghijklmnopqrstuvwxyz0123\n"
    row = pipeline.generate(session="s", new_markdown=md, overview_rev=1, prev=None,
                            keyframe=EchoRenderer(), delta=EchoRenderer())[0]
    assert "ghp_" not in json.dumps(row)
    assert set(row["input_hashes"]) == {"new_markdown", "prev_markdown", "prev_html", "primer", "kit"}


def test_echo_page_structure():
    page = echo_page("# Title\n\n## Needs\n- a\n\npara text\n")
    assert page.startswith('<k-page><k-header id="header"><k-title>Title</k-title>')
    assert 'title="Needs"' in page and "<k-card" in page


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_llm_renderer_request_and_usage():
    seen = {}

    def opener(req, timeout=None, **kw):
        seen["body"] = json.loads(req.data)
        seen["auth"] = req.headers.get("Authorization")
        return _Resp(json.dumps({"model": "m-actual", "choices": [{"message": {"content": "```html\n<k-page></k-page>\n```"}}],
                                 "usage": {"prompt_tokens": 100, "completion_tokens": 9, "cost": 0.002,
                                           "prompt_tokens_details": {"cached_tokens": 80}}}).encode())
    r = LLMRenderer(model="anthropic/claude-haiku-5.5", api_key=lambda: "k", opener=opener)
    req = RenderRequest(mode="keyframe", new_markdown="# x", kit_version="k", primer_version="p", primer="PRIMER")
    res = r.render(req)
    assert res.output == "<k-page></k-page>" and res.model == "m-actual" and res.cost_usd == 0.002
    assert (res.usage.input_tokens, res.usage.output_tokens, res.usage.cached_tokens) == (100, 9, 80)
    sys_msg = seen["body"]["messages"][0]["content"][0]
    assert sys_msg["text"] == "PRIMER" and sys_msg["cache_control"] == {"type": "ephemeral"}
    assert seen["auth"] == "Bearer k" and seen["body"]["usage"] == {"include": True}


def test_http_renderer_speaks_the_contract():
    seen = {}

    def opener(req, timeout=None):
        seen["body"] = json.loads(req.data)
        return _Resp(json.dumps({"output": "<k-ops></k-ops>", "model": "special-1", "latency_ms": 7,
                                 "usage": {"input_tokens": 3, "output_tokens": 4}}).encode())
    r = HttpRenderer("http://gpu.local/render", opener=opener)
    res = r.render(RenderRequest(mode="delta", new_markdown="b", prev_markdown="a", kit_version="k",
                                 primer_version="p", primer="P"))
    assert seen["body"]["contract"] == "summary-render/1" and seen["body"]["prev_markdown"] == "a"
    assert res.model == "special-1" and res.usage.output_tokens == 4 and res.renderer == "http:http://gpu.local/render"
