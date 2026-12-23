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
