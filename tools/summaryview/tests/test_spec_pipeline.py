import json
from pathlib import Path

from tools.summaryview import faithfulness, rules, spec_pipeline as sp
from tools.summaryview.contract import RenderResult, Usage

FIX = Path(__file__).resolve().parents[1] / "fixtures"
V0 = (FIX / "coordinator-v0.md").read_text()
V1 = (FIX / "coordinator-v1.md").read_text()


class Stub:
    id = "stub"

    def __init__(self, fn):
        self.fn, self.calls = fn, []

    def render(self, req):
        self.calls.append(req)
        return RenderResult(output=self.fn(req), renderer="stub", model="stub", latency_ms=3, usage=Usage(1, 2))


def rules_keyframe(req):
    return json.dumps(rules.to_spec(req.new_markdown))


def test_faithfulness_drops_an_invented_option_only():
    spec = rules.to_spec(V0)
    q = next(e for e in spec["views"][0]["elements"] if "late fees" in e["slots"]["ask"].lower())
    q["slots"]["options"] = [{"label": "Yes"}, {"label": "No"}]
    spec["header"]["sub"] = "about 99 things"
    cleaned, v = faithfulness.check(spec, V0)
    labels = [o["label"] for e in cleaned["views"][0]["elements"] if e["id"] == q["id"] for o in e["slots"]["options"]]
    assert labels == ["Yes"]
    assert any("'No' is not in the overview" in x for x in v) and any("99" in x for x in v)
    assert "99" not in cleaned["header"]["sub"]
    assert faithfulness.check(rules.to_spec(V0), V0)[1] == []


def test_apply_ops():
    spec = rules.to_spec(V0)
    first = spec["views"][0]["elements"][0]["id"]
    out, res = sp.apply_ops(spec, [
        {"op": "remove", "id": first},
        {"op": "prepend", "view": "Active", "element": {"element": "callout", "id": "c1",
                                                         "slots": {"tone": "warn", "text": "x"}}},
        {"op": "replace", "id": "nope", "element": {}},
        {"op": "explode"}])
    assert res["applied"] == 2 and len(res["failed"]) == 2
    assert out["views"][0]["elements"][0]["id"] == "c1"
    assert all(e["id"] != first for e in out["views"][0]["elements"])


def test_keyframe_delta_and_escalation():
    kf = Stub(rules_keyframe)
    r0 = sp.generate(session="s", new_markdown=V0, overview_rev=1, prev=None, keyframe=kf, delta=kf)
    assert [(r["mode"], r["outcome"]) for r in r0] == [("keyframe", "ok")]
    assert r0[0]["representation"] == "spec" and r0[0]["output"]["spec"]["views"]
    assert "<k-toggle" in r0[0]["output"]["html"]
    prev = sp.previous_from(r0[0], 1, V0, 1)
    first = r0[0]["output"]["spec"]["views"][0]["elements"][0]["id"]
    good = Stub(lambda req: json.dumps({"ops": [{"op": "remove", "id": first}]}))
    r1 = sp.generate(session="s", new_markdown=V1, overview_rev=2, prev=prev, keyframe=kf, delta=good)
    assert [(r["mode"], r["outcome"]) for r in r1] == [("delta", "ok")]
    assert '"CURRENT SPEC' not in good.calls[0].prev_spec and good.calls[0].representation == "spec"
    assert r1[0]["inputs"]["prev_spec"] and r1[0]["deltas_since_keyframe"] == 1
    bad = Stub(lambda req: json.dumps({"ops": [{"op": "replace", "id": "ghost", "element": {"element": "callout"}}]}))
    r2 = sp.generate(session="s", new_markdown=V1, overview_rev=2, prev=prev, keyframe=kf, delta=bad)
    assert [(r["mode"], r["outcome"]) for r in r2] == [("delta", "escalated"), ("keyframe", "ok")]
    junk = Stub(lambda req: "not json at all")
    r3 = sp.generate(session="s", new_markdown=V0, overview_rev=1, prev=None, keyframe=junk, delta=junk)
    assert r3[0]["outcome"] == "rejected"


def _q(ask, *labels):
    return {"catalog": "status-catalog/0", "header": {"headline": "h"}, "views": [{"label": "Active", "elements": [
        {"element": "question-card", "id": "q", "slots": {"ask": ask, "options": [{"label": l} for l in labels]}}]}]}


def test_faithfulness_tolerates_point_of_view_word_forms_and_number_words():
    md = ("1. **Who can call the GPU route:** only your own machines, or org sessions too?\n"
          "- Either launch one session and check which model it reports.\n"
          "- The list shows exactly the six expected rows, refreshed every minute or two.\n")
    _, v = faithfulness.check(_q("Who can call the GPU route?", "Only my machines", "Org sessions too"), md)
    assert v == []
    _, v = faithfulness.check(_q("Launch one session and check which model it reports?",
                                 "Check the reported model"), md)
    assert v == []
    spec = _q("Who can call the GPU route?", "Only my machines")
    spec["header"]["sub"] = "6 rows, every 1–2 minutes, 5–10 sessions"
    cleaned, v = faithfulness.check(spec, md)
    assert v == ["header.sub: number(s) 5, 10 not in the overview"]
    assert cleaned["header"]["sub"] == "6 rows, every 1–2 minutes, …–… sessions"   # no partial-number mangling


def test_delta_leaving_stale_content_escalates():
    kf = Stub(rules_keyframe)
    r0 = sp.generate(session="s", new_markdown=V0, overview_rev=1, prev=None, keyframe=kf, delta=kf)
    prev = sp.previous_from(r0[0], 1, V0, 1)
    stale = Stub(lambda req: json.dumps({"ops": [{"op": "prepend", "view": "Active", "element": {
        "element": "callout", "id": "c9", "slots": {"tone": "warn", "text": "4711 things broke"}}}]}))
    rows = sp.generate(session="s", new_markdown=V1, overview_rev=2, prev=prev, keyframe=kf, delta=stale)
    assert [(r["mode"], r["outcome"]) for r in rows] == [("delta", "escalated"), ("keyframe", "ok")]
    assert "faithfulness" in rows[0]["error"]
