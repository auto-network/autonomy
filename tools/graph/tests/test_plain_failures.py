"""A session with nothing to read, and a refused broadcast, are said in a
sentence and with exit code 1: no traceback, no bare status code."""

import io
import json
import sys
import urllib.error

import pytest

from tools.graph import cli

NAME = "auto-0101-101010-3"


@pytest.fixture
def graph(monkeypatch, capsys):
    monkeypatch.setenv("CROSSTALK_TOKEN", "t")
    monkeypatch.setenv("GRAPH_API", "https://localhost:1")
    monkeypatch.setattr(cli, "_qualify_bare_session_name", lambda name: name)     # asks the other computers

    def run(*words):
        monkeypatch.setattr(sys, "argv", ["graph", *words])
        code = 0
        try:
            cli.main()
        except SystemExit as e:
            code = e.code or 0
        said = capsys.readouterr()
        return code, said.out, said.err
    return run


class _Server(cli.HttpClient):
    """Knows no conversation under a session's name, as before one is taken in."""

    def __init__(self, error):
        self.error = error

    def get_session_record(self, name):
        raise LookupError(name)

    def list_session_status(self, **_kw):
        return []

    def _get(self, path, *a, **kw):
        raise self.error

    def get_source(self, source_id, **_kw):
        raise self.error


@pytest.mark.parametrize("words", [("tail", NAME, "5"), ("context", NAME, "last"), ("context", NAME, "3"), ("read", NAME)])
def test_a_session_without_a_conversation_is_said_plainly(graph, monkeypatch, words):
    monkeypatch.setattr(cli, "get_client", lambda: _Server(ValueError(f"malformed source_id: '{NAME}'")))
    code, out, err = graph(*words)
    assert code == 1
    assert f"Nothing to read under {NAME}." in err and "malformed" not in out + err


def test_any_other_error_is_not_hidden(graph, monkeypatch):
    monkeypatch.setattr(cli, "get_client", lambda: _Server(ValueError("schema validation failed")))
    with pytest.raises(ValueError, match="schema"):
        graph("read", NAME)


@pytest.fixture
def broadcast(graph, monkeypatch):
    import time
    import urllib.request

    def run(answers):
        class Reply:
            def __init__(self, body):
                self.body = body

            def read(self):
                return json.dumps(self.body).encode()

        def urlopen(req, timeout=None, context=None):
            if req.full_url.endswith("/active_sessions"):
                return Reply([{"session_id": n, "last_activity": time.time()} for n in answers])
            answer = answers[json.loads(req.data)["target"]]
            if answer is None:
                return Reply({"delivered": True})
            status, body = answer
            raise urllib.error.HTTPError(req.full_url, status, "Bad Request", {}, io.BytesIO(body))
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(cli, "_get_session_name", lambda: "me")
        return graph("crosstalk", "broadcast", "hello")
    return run


REFUSED = (400, b'{"error": "message must not contain that"}')


def test_a_refused_broadcast_says_why_once_and_fails(broadcast):
    code, out, err = broadcast({"a": REFUSED, "b": REFUSED})
    assert code == 1
    assert err.count("message must not contain that") == 1 and "to a, b:" in err
    assert "reached nobody" in err and "\u2713" not in out + err


def test_a_broadcast_that_reached_some_names_the_others(broadcast):
    code, out, err = broadcast({"a": None, "b": (502, b"<html>")})
    assert code == 0
    assert "Broadcast sent to 1 of 2" in out and "Failed to send to b: HTTP Error 502" in err


def test_a_broadcast_that_reached_everybody_is_as_before(broadcast):
    assert broadcast({"a": None, "b": None}) == (0, "  \u2713 Broadcast sent to 2 of 2 live sessions\n", "")
