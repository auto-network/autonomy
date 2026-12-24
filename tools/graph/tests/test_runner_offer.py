"""``graph runner offer`` says what offering a computer opens, and offers it
only with a clear yes."""

import sys

import pytest

from tools.graph import cli


class _Client(cli.HttpClient):
    def __init__(self, reply):
        self.reply, self.asked = reply, []

    def org_runner_set(self, org, offered, capacity=None):
        self.asked.append((org, offered))
        return self.reply


def _run(monkeypatch, *words, terminal=False, answer="", reply=None):
    client = _Client(reply or {"ok": True, "withdrawn": True, "offer": {"capacity": 4}})
    monkeypatch.setattr(cli, "get_client", lambda: client)
    monkeypatch.setattr(sys, "argv", ["graph", "runner", *words])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: terminal, raising=False)

    def ask(_prompt):
        if isinstance(answer, type):
            raise answer
        return answer
    monkeypatch.setattr("builtins.input", ask)
    code = 0
    try:
        cli.main()
    except SystemExit as e:
        code = e.code or 0
    return client.asked, code


def _says_what_it_opens(out):
    return cli.RUNNER_OFFER_NOTICE in out and "graph runner withdraw harbour" in out


@pytest.mark.parametrize("answer", ["y", "Yes "])
def test_a_yes_at_the_terminal_offers_it(monkeypatch, capsys, answer):
    asked, code = _run(monkeypatch, "offer", "harbour", terminal=True, answer=answer)
    out = capsys.readouterr().out
    assert asked == [("harbour", True)] and code == 0
    assert _says_what_it_opens(out) and "Offered this machine to harbour (capacity 4)" in out


@pytest.mark.parametrize("answer", ["", "n", "what?", EOFError, KeyboardInterrupt])
def test_anything_else_offers_nothing(monkeypatch, capsys, answer):
    asked, code = _run(monkeypatch, "offer", "harbour", terminal=True, answer=answer)
    out = capsys.readouterr().out
    assert asked == [] and code == 1
    assert _says_what_it_opens(out) and "Not offered." in out


def test_without_a_terminal_it_takes_the_flag(monkeypatch, capsys):
    asked, code = _run(monkeypatch, "offer", "harbour")
    said = capsys.readouterr()
    assert asked == [] and code == 1
    assert _says_what_it_opens(said.out) and "--yes" in said.err
    asked, code = _run(monkeypatch, "offer", "harbour", "--yes")
    assert asked == [("harbour", True)] and code == 0
    assert _says_what_it_opens(capsys.readouterr().out)


def test_taking_it_back_asks_nothing(monkeypatch, capsys):
    asked, code = _run(monkeypatch, "withdraw", "harbour")
    assert asked == [("harbour", False)] and code == 0
    assert cli.RUNNER_OFFER_NOTICE not in capsys.readouterr().out
