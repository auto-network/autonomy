"""The served page in Chromium (tests/browser)."""
import re
from pathlib import Path

import pytest

from tools.dashboard.plugins.summary.tests import browser

PAGE = Path(__file__).parents[1] / "page" / "summary-view.html"


@pytest.mark.parametrize("name", ["card_page", "questions_button", "own_microphone", "card_link", "auto", "auto_note", "auto_opens", "auto_flame", "sections", "rows", "overview", "swipe", "glide", "glide_touch", "glide_row", "place", "least_seen", "cards", "sent", "asked", "fits", "foot", "overview_phone", "card_talk", "own", "leaves", "document", "document_answers", "document_voice", "document_proposed", "talk", "flip", "gone", "replies", "seen", "recheck", "offered", "empty", "silent", "lines", "again", "closed", "last_word", "underway", "underway_talk", "locked", "box_owner", "kept_for", "kept_back", "edit", "better", "comments", "comments_more", "comments_spoken", "comments_first", "answer_shown", "picked", "inside", "tap_opens", "one_dismiss", "orgs", "first_session", "row", "clear", "clear_engine", "send_last", "send_touched", "picture", "final", "quiet", "sign_in", "wide_words", "areas", "look_again", "links", "still_loading", "no_answer", "whole_reply", "question_filter", "line_chat", "first_minute", "stopped", "stopped_small", "stopped_wide", "card_links", "auto_frame", "control", "signin_refused"])
def test_in_chromium(name):
    assert "PASS" in browser.run(name)


def names_of(line: str) -> list[str]:
    """The variables a `var` line of the page declares, up to its first semicolon."""
    depth, parts = 0, [""]
    for ch in line:
        depth += (ch in "([{") - (ch in ")]}")
        if ch == ";" and not depth:
            break
        if ch == "," and not depth:
            parts.append("")
        else:
            parts[-1] += ch
    return [m.group(1) for m in (re.match(r"\s*(\w+)\s*(?:=|$)", x) for x in parts) if m]


def test_no_name_of_the_page_is_declared_twice():
    """The later one silently takes the place of the first: a second back_()
    took the left arrow key from the pile, and a function left_() was the
    number of that name when it was called."""
    page = PAGE.read_text()
    functions = re.findall(r"^ function (\w+)\(", page, re.M)
    variables = [n for line in re.findall(r"^ var ([^\n]*)", page, re.M) for n in names_of(line)]
    assert len(functions) > 100 and len(variables) > 50 and names_of("a=1,b=f(2,3),c={x:1,y:[4,5]},d;e=6") == ["a", "b", "c", "d"]
    names = functions + list(dict.fromkeys(variables))
    assert [n for n in set(names) if names.count(n) > 1] == []


#: In tests/browser, but no check of its own: what the checks share.
SHARED = {"closed_world", "kept_world", "played_rule", "row_page", "served", "touch"}


def test_every_browser_check_is_started_by_a_test():
    """A check nobody starts is green forever: locked.cjs was in no full run until somebody looked."""
    here = Path(__file__).parent
    files = {f.stem for f in (here / "browser").glob("*.cjs")}
    listed = next(m for m in test_in_chromium.pytestmark if m.name == "parametrize").args[1]
    started = set(listed) | {n for f in here.glob("test_*.py") for n in re.findall(r"""browser\.run\(["'](\w+)["']\)""", f.read_text())}
    assert SHARED <= files, f"no longer there: {SHARED - files}"
    assert not files - SHARED - started, f"no test starts {sorted(files - SHARED - started)}: add it to the list of test_in_chromium"
    assert not started - files, f"started, but not there: {sorted(started - files)}"
