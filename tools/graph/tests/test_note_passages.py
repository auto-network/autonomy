"""Splitting a note into sentences that trace back to its source."""
import pytest

from tools.graph import note_passages as np


def cut(body, start, end):
    raw = body.encode("utf-16-le", "surrogatepass")
    return raw[start * 2:end * 2].decode("utf-16-le", "surrogatepass")


def sources(body):
    return [[cut(body, s["start"], s["end"]) for s in b["sentences"]] for b in np.split(body)]


def shown(body):
    return ["".join(x["t"] for x in s["spans"]) for b in np.split(body) for s in b["sentences"]]


RULES = """## How to close the workshop

Read this once. It takes a minute.

1. **Check the kiln.** Its door sticks, so push. When it won't latch, tell someone: `call desk`. *(Safety; kiln)*
2. **Lock up.** Both doors, e.g. the side one. See [the map. It helps](https://example.org/a_(b)).
   This line wraps onto the next.
"""


def test_rules_split_into_leads_and_sentences():
    blocks = np.split(RULES)
    assert [(b["kind"], b["level"], b["marker"]) for b in blocks] == [
        ("heading", 2, ""), ("paragraph", 0, ""), ("item", 0, "1."), ("item", 0, "2.")]
    assert sources(RULES)[2] == ["**Check the kiln.**", "Its door sticks, so push.",
                                 "When it won't latch, tell someone: `call desk`.", "*(Safety; kiln)*"]
    assert [s["lead"] for s in blocks[2]["sentences"]] == [True, False, False, False]
    assert blocks[2]["sentences"][0]["spans"] == [{"t": "Check the kiln.", "b": True}]
    assert blocks[2]["sentences"][2]["spans"][1] == {"t": "call desk", "c": True}
    assert sources(RULES)[3][1:] == ["Both doors, e.g. the side one.",
                                     "See [the map. It helps](https://example.org/a_(b)).",
                                     "This line wraps onto the next."]
    assert "See the map. It helps." in shown(RULES)


@pytest.mark.parametrize("text, expected", [
    ("Version 1.2 is out. It works.", ["Version 1.2 is out.", "It works."]),
    ("Ask Dr. Reed. He knows.", ["Ask Dr. Reed.", "He knows."]),
    ("**One. Two.** Three.", ["**One. Two.**", "Three."]),
    ('She said "stop." Then left.', ['She said "stop."', "Then left."]),
    ("Run `a. B` now. Done!  Really?", ["Run `a. B` now.", "Done!", "Really?"]),
    ("Fire 🔥 first. Émile next. 🎉 Last.", ["Fire 🔥 first.", "Émile next.", "🎉 Last."]),
    ("No stop at the end", ["No stop at the end"]),
    ("wait... what? ok", ["wait... what? ok"]),
])
def test_where_sentences_end(text, expected):
    assert sources(text) == [expected]


def test_what_is_not_prose_is_one_piece():
    body = "| a | b |\n|---|---|\n| 1. X | 2 |\n\n```py\nx = 1. Y\n\n# no\n```\n\n---\n\n<b>Hi. There.</b>\n\n    code. Here\n"
    assert [(b["kind"], len(b["sentences"])) for b in np.split(body)] == [
        ("table", 1), ("code", 1), ("rule", 1), ("other", 1), ("code", 1)]
    assert sources(body)[1] == ["```py\nx = 1. Y\n\n# no\n```"]


def test_quotes_and_nested_lists():
    body = "> One. Two\n> more.\n\n- top\n  - under. It is\n    deep\n"
    assert shown(body)[:2] == ["One.", "Two more."]
    assert [(b["kind"], b["level"]) for b in np.split(body)] == [("quote", 0), ("item", 0), ("item", 1)]


def test_a_new_paragraph_in_a_piece_of_prose_is_marked():
    assert np.shown("A **title**\n\nIts first\nline.") == [
        {"t": "A "}, {"t": "title", "b": True}, {"t": "", "br": True}, {"t": "Its first line."}]
    assert np.shown("One line.\n") == [{"t": "One line."}]


def test_a_quote_further_down_keeps_its_place():
    assert sources("Before it. All of it.\n\n>\n> First here. Then\n> this.\n\nAfter.\n") == [
        ["Before it.", "All of it."], ["First here.", "Then\n> this."], ["After."]]


def test_markup_shows_as_words():
    assert shown(r"A \*star\*, snake_case_name, 2 * 3 * 4 and __bold _both_ here__.") == [
        "A *star*, snake_case_name, 2 * 3 * 4 and bold both here."]
    assert np._spans("**a *b* c**") == [{"t": "a ", "b": True}, {"t": "b", "b": True, "i": True}, {"t": " c", "b": True}]


BODIES = [RULES, "", "\n\n", "# \n", "a", "\r\n# T\r\n\r\nOne. Two.\r\n- x\r\n", "🔥" * 3 + ". A 🔥.\n\n🔥 B.",
          "**open. Never closed", "```\nnever closed. Really", "1) a\n2) b\n* c\n+ d", "> \n> a", ">\n>\n> One. Two.\n>\n> Three.\n", "Setext\n======\nBody. Here."]


@pytest.mark.parametrize("body", BODIES)
def test_nothing_is_lost_or_covered_twice(body):
    at, left = 0, ""
    for b in np.split(body):
        for s in b["sentences"]:
            assert at <= s["start"] < s["end"]
            left += cut(body, at, s["start"])
            text = cut(body, s["start"], s["end"])
            assert text == text.strip()
            at = s["end"]
    left += cut(body, at, len(body.encode("utf-16-le")) // 2)
    assert not any(c.isalpha() for c in left), left


def test_a_link_says_where_it_leads_and_only_where_a_page_may_go():
    spans = lambda text: np.split(text)[0]["sentences"][0]["spans"]  # noqa: E731
    assert spans("See **[the *plan*](https://x.example/p?a=1)** now") == [
        {"t": "See "}, {"t": "the ", "b": True, "h": "https://x.example/p?a=1"}, {"t": "plan", "b": True, "i": True, "h": "https://x.example/p?a=1"}, {"t": " now"}]
    assert spans("Ask graph://850376e9-3f5.")[1] == {"t": "another note", "h": "/graph/850376e9-3f5"}
    assert spans("At https://x.example/a_b.")[1:] == [{"t": "https://x.example/a_b", "h": "https://x.example/a_b"}, {"t": "."}]
    for bad in ("javascript:alert(1)", "//evil.example", "data:text/html,x", "x.html", "/\\\\evil.example"):
        assert spans(f"A [word]({bad}) here") == [{"t": "A word here"}]


def test_what_is_not_prose_can_be_shown_as_what_it_is():
    table, code, picture, item = np.split(
        "| Day | **Who** |\n|---|:-:|\n| Fri | a \\| [Sam](/a) |\n\n```py\na = 1\n\nb\n```\n\n![Shed](graph://ab12cd34-567)\n\n- [x] Swept.\n")
    assert table["rows"] == [[[{"t": "Day"}], [{"t": "Who", "b": True}]], [[{"t": "Fri"}], [{"t": "a | "}, {"t": "Sam", "h": "/a"}]]]
    assert code["text"] == "a = 1\n\nb" and picture["images"] == [{"alt": "Shed", "src": "/api/attachment/ab12cd34-567"}]
    assert item["sentences"][0]["spans"] == [{"t": "\u2611 Swept."}]
    assert "images" not in np.split("![x](https://x.example/a.png)")[0]


def test_a_line_of_pictures_is_a_gallery_and_a_design_link_alone_is_the_design():
    design = "3c7e290b-509e-488c-b04f-ed16569efbdf"
    body = (f"Look:\n![One](graph://ab12cd34-567) ![Two](graph://ab12cd34-568)\n[The new page](/design/{design}?machine=studio)\n"
            f"Words after, with [the same](/design/{design}) link among them.")
    words, gallery, shown, after = np.split(body)
    assert words["kind"] == "paragraph" and after["kind"] == "paragraph"
    assert [(p["alt"], p["src"]) for p in gallery["images"]] == [("One", "/api/attachment/ab12cd34-567"), ("Two", "/api/attachment/ab12cd34-568")]
    assert shown["design"] == {"title": "The new page", "path": f"/design/{design}?machine=studio"}


def test_a_saved_text_about_a_screen_without_a_picture_is_told_how_to_add_one(capsys):
    from tools.graph import cli
    cli._say_warnings({"content": "The page has a button. Tap the card to open it."})
    assert "--gallery FOLDER" in capsys.readouterr().out
    for quiet in ("The relay counts bytes each hour and stores the sum.",
                  "The page has a button. Tap the card. ![The card](graph://ab12cd34-567)",
                  "The page has a button. Tap the card. [The card](/design/3c7e290b-509e-488c-b04f-ed16569efbdf)", None):
        cli._say_warnings({"content": quiet})
        assert capsys.readouterr().out == ""
