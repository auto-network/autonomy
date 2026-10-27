"""graph read labels a turn by its speaker on the API path, and the note and
comment verbs accept --org so a host caller can name the note's organization."""

import subprocess
import sys
from types import SimpleNamespace

from tools.graph import cli


class _FakeClient:
    def __init__(self, payload):
        self._payload = payload

    def _get(self, path):
        return self._payload


def _read(monkeypatch, capsys, entries, source_type="conversation"):
    monkeypatch.setattr(cli, "_mark_read", lambda *_a, **_k: None)
    monkeypatch.setattr(cli, "_print_session_header_chip", lambda *_a, **_k: None)
    payload = {"source": {"id": "s1", "type": source_type, "title": "t"}, "entries": entries}
    args = SimpleNamespace(max_chars=None, json=False, all_comments=False)
    cli._cmd_read_via_api(args, "s1", None, _FakeClient(payload))
    return capsys.readouterr().out


def test_an_api_read_labels_user_and_assistant_turns_by_role(monkeypatch, capsys):
    """The HTTP read path returns ``role`` but no ``entry_type``; every turn
    used to print as ASSISTANT."""
    out = _read(monkeypatch, capsys, [
        {"turn_number": 1, "role": "user", "content": "the question"},
        {"turn_number": 2, "role": "assistant", "content": "the answer"},
    ])
    assert "T1 · USER" in out and "T2 · ASSISTANT" in out


def test_a_host_shaped_entry_still_labels_by_entry_type(monkeypatch, capsys):
    out = _read(monkeypatch, capsys, [
        {"turn_number": 1, "role": "claude-opus", "entry_type": "thought", "content": "q"},
        {"turn_number": 2, "role": "claude-opus", "entry_type": "derivation", "content": "a"},
    ])
    assert "T1 · USER" in out and "T2 · ASSISTANT" in out


def test_note_and_comment_accept_an_org():
    for verb in ("note", "comment"):
        help_text = subprocess.run([sys.executable, "-m", "tools.graph", verb, "--help"],
                                   capture_output=True, text=True).stdout
        assert "--org" in help_text, verb
