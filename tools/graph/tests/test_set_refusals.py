"""Whatever ``graph set`` is refused, it says the refusal's own sentence and
ends with exit code 1. A fault keeps its traceback."""

import io
import json
import sys
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from tools.graph import cli, client, set_cmd

ID = "0" * 8 + "-000"
WRITES = [
    ("add", "harbour.boats#1", "--key", "pelican", "--inline", "{}"), ("override", ID, "--inline", "{}"),
    ("exclude", ID), ("promote", ID, "--to", "published"), ("deprecate", ID), ("undeprecate", ID), ("remove", ID),
    ("migrate", "harbour.boats", "--to-rev", "2"),
]
READS = [("members", "harbour.boats"), ("read", "harbour.boats", "pelican")]
REFUSALS = [
    (403, "only the dashboard writes this set"), (400, "no such field"), (404, "no such row"), (500, "the store is busy"),
]


@pytest.fixture
def graph_set(monkeypatch, capsys):
    monkeypatch.setenv("GRAPH_API", "https://localhost:1")
    monkeypatch.setenv("CROSSTALK_TOKEN", "t")
    http = client.HttpClient("https://localhost:1")
    monkeypatch.setattr(set_cmd, "get_client", lambda: http)
    monkeypatch.setattr(set_cmd, "_resolve_address", lambda args, **_kw: ID)
    monkeypatch.setattr(set_cmd, "_resolve_target_address", lambda args: ID)

    def run(*words):
        monkeypatch.setattr(sys, "argv", ["graph", "set", *words])
        with pytest.raises(SystemExit) as end:
            cli.main()
        return end.value.code, capsys.readouterr()
    return run


def _answer(monkeypatch, status, body):
    def urlopen(req, **_kw):
        raise urllib.error.HTTPError(req.full_url, status, "refused", {}, io.BytesIO(body))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize("status,sentence", REFUSALS)
@pytest.mark.parametrize("words", WRITES + READS, ids=lambda w: w[0])
def test_a_refusal_is_its_sentence_alone(graph_set, monkeypatch, words, status, sentence):
    _answer(monkeypatch, status, json.dumps({"error": sentence}).encode())
    code, said = graph_set(*words)
    assert code == 1
    if (words[0], status) == ("read", 404):
        sentence = "no member matches ('harbour.boats', 'pelican')"       # it says what it looked for
    assert sentence in said.err and len(said.err.strip().splitlines()) == 1
    assert "\u2713" not in said.out


def test_a_row_of_another_organization_is_said_too(graph_set, monkeypatch):
    _answer(monkeypatch, 409, json.dumps({"error": "x", "origin_org": "light", "target_id": ID}).encode())
    code, said = graph_set("deprecate", ID)
    assert code == 1 and "light" in said.err and "Traceback" not in said.err


def test_a_server_that_is_not_there_is_said_too(graph_set, monkeypatch):
    def urlopen(req, **_kw):
        raise urllib.error.URLError("refused")
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    code, said = graph_set("exclude", ID)
    assert code == 1 and "Cannot reach" in said.err


@pytest.mark.parametrize("fault", [KeyError("payload"), IndexError("0"), TypeError("no"), ValueError("not a number"),
                                   PermissionError(13, "Permission denied")])
def test_a_fault_keeps_its_traceback(monkeypatch, fault):
    def broken(_args):
        raise fault
    with pytest.raises(type(fault)):
        set_cmd.run(SimpleNamespace(func=broken))


@pytest.mark.parametrize("words", [("set", "members", "harbour.boats", "--org", "light"),
                                   ("search", "boats", "--org", "light"), ("sources", "--org", "light"), ("sessions", "--status")])
@pytest.mark.parametrize("status", [401, 403])
def test_any_command_that_is_not_allowed(monkeypatch, capsys, words, status):
    monkeypatch.setenv("GRAPH_API", "https://localhost:1")
    http = client.HttpClient("https://localhost:1")
    monkeypatch.setattr(cli, "get_client", lambda: http)
    monkeypatch.setattr(set_cmd, "get_client", lambda: http)
    said = "This session belongs to your own space, not to light. Start a session in light for this."
    _answer(monkeypatch, status, json.dumps({"error": said}).encode())
    monkeypatch.setattr(sys, "argv", ["graph", *words])
    with pytest.raises(SystemExit) as end:
        cli.main()
    assert end.value.code == 1
    assert capsys.readouterr().err.strip() == f"Error: {said}"


def test_any_other_error_of_any_other_command_goes_on_as_it_was(monkeypatch):
    http = client.HttpClient("https://localhost:1")
    monkeypatch.setattr(cli, "get_client", lambda: http)
    _answer(monkeypatch, 500, b'{"error": "the store is busy"}')
    monkeypatch.setattr(sys, "argv", ["graph", "sources"])
    with pytest.raises(client.GraphHttpError, match="busy"):
        cli.main()


def test_what_only_the_operator_can_do_is_said_in_plain_words(monkeypatch, capsys):
    http = client.HttpClient("https://localhost:1")
    monkeypatch.setattr(cli, "get_client", lambda: http)
    _answer(monkeypatch, 403, b'{"error": "global operator authority required"}')
    with pytest.raises(client.GraphHttpError) as told:
        http._get("/api/x")
    assert told.value.body["error"] == "global operator authority required"      # what is compared stays
    monkeypatch.setattr(sys, "argv", ["graph", "sources"])
    with pytest.raises(SystemExit) as end:
        cli.main()
    assert end.value.code == 1
    assert capsys.readouterr().err == (
        "Error: Only the operator can do this, on the dashboard or in a host terminal on this computer.\n")
