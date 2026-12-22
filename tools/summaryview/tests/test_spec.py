from pathlib import Path

from tools.summaryview import catalog, rules, templates, vocabulary

COORD = (Path(__file__).resolve().parents[1] / "fixtures" / "coordinator-v0.md").read_text()


def test_validate_drops_unknown_and_bounds_slots():
    spec, v = catalog.validate({"header": {"headline": "H", "phase": "nope"},
                                "views": [{"label": "Active", "elements": [
                                    {"element": "question-card", "id": "q", "slots": {
                                        "ask": "A" * 500, "options": [{"label": "x"}] * 9, "evil": "<script>"}},
                                    {"element": "iframe", "id": "z", "slots": {}}]}]})
    els = spec["views"][0]["elements"]
    assert [e["element"] for e in els] == ["question-card"]
    assert len(els[0]["slots"]["ask"]) == 200 and len(els[0]["slots"]["options"]) == 4
    msgs = " ".join(v)
    assert "unknown element 'iframe'" in msgs and "unknown slot 'evil'" in msgs and "not one of" in msgs


def test_rules_map_schema_v0_into_three_views():
    spec = rules.to_spec(COORD)
    assert [v["label"] for v in spec["views"]] == ["Active", "Backlog", "Cleanup"]
    active = [e["element"] for e in spec["views"][0]["elements"]]
    assert active[:3] == ["question-card"] * 3 and "session-list" in active
    assert spec["header"]["phase"] == "handing-off"


def test_templates_escape_text_and_pass_the_kit_lint():
    spec = rules.to_spec(COORD)
    spec["views"][0]["elements"][0]["slots"]["ask"] = '<img src=x onerror=alert(1)> "q"'
    html = templates.render(spec)
    _, lint = vocabulary.sanitize(html)
    assert lint.ok, lint.violations
    assert "<img" not in html and "&lt;img" in html
    assert '<k-toggle id="views">' in html and html.count("<k-view ") == 3
