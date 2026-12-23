"""What ``graph landing`` sends for what is typed, wherever the words stand."""
from __future__ import annotations

import argparse

import pytest

from tools.graph import landing_cmd


@pytest.fixture
def typed(monkeypatch):
    sent = []
    monkeypatch.setattr(landing_cmd, "_call", lambda method, path, body=None: sent.append((path, body)) or {})
    monkeypatch.setattr(landing_cmd, "_show", lambda *_a: None)

    def run(*words):
        parser = argparse.ArgumentParser()
        landing_cmd.register(parser.add_subparsers())
        args = parser.parse_args(["landing", *words])
        args.func(args)
        [(path, body)] = sent
        return path, body
    return run


@pytest.mark.parametrize("words", [("--clear", "read in full"), ("read in full", "--clear"),
                                   ("--clear", "read", "in", "full"), ("read", "--clear", "in full")])
def test_a_clearance_takes_its_words_before_or_after(typed, words):
    assert typed("review", "r1", *words) == ("/api/landing/r1/review", {"clear": True, "text": "read in full"})


@pytest.mark.parametrize("words", [("--not-clear", "it leaks"), ("it leaks", "--not-clear")])
def test_a_refusal_keeps_its_reason(typed, words):
    assert typed("review", "r1", *words) == ("/api/landing/r1/review", {"clear": False, "text": "it leaks"})


def test_a_clearance_needs_no_words_and_a_refusal_does(typed):
    with pytest.raises(SystemExit, match="Say what is wrong"):
        typed("review", "r1", "--not-clear")
    assert typed("review", "r1", "--clear")[1] == {"clear": True, "text": ""}


@pytest.mark.parametrize("words", [("--clear", "--not-clear"), ()])
def test_a_review_says_one_of_the_two(typed, words):
    with pytest.raises(SystemExit):
        typed("review", "r1", *words)


@pytest.mark.parametrize("words", [("wide pass", "--passed", "5", "--failed", "1"),
                                   ("--passed", "5", "--failed", "1", "--note", "wide", "pass")])
def test_a_test_report_says_which(typed, words):
    assert typed("tested", "r1", *words) == ("/api/landing/r1/tested", {"passed": 5, "failed": 1, "text": "wide pass"})
