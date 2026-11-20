"""The mock DAO's session rows have the production registry's shapes."""

import json


def test_a_session_without_topics_has_an_empty_topic_list(tmp_path, monkeypatch):
    """The card renders topics with x-for. Production's registry gives a list
    (session_monitor.get_registry). A mock string "[]" was walked character
    by character, drawing "[ · ]" under every card in mock screenshots
    (2026-11-20)."""
    from tools.dashboard.dao import mock

    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps({"active_sessions": [
        {"tmux_name": "auto-1120-033000", "session_id": "auto-1120-033000",
         "type": "container"}]}))
    monkeypatch.setattr(mock, "FIXTURE_PATH", fixture)
    (row,) = mock.get_active_sessions()
    assert row["topics"] == []
