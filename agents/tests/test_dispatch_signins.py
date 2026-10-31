"""auto-u0q28 step 1: a launcher that cannot open the vault (the dispatcher's
container) has the dashboard choose, open and deliver its sign-ins; it
learns only the account id and the filenames its argv waits for."""

from __future__ import annotations

import json

import pytest

from agents import session_launcher as sl
from agents.tests.test_choose_reads_no_vault import accounts  # noqa: F401 -- fixture
from agents.tests.test_session_launcher import (  # noqa: F401 -- fixtures
    _run,
    captured_run,
    fake_crosstalk,
    neutralize_launch_preflight,
    platform_snapshot,
    signin_deliveries,
)
from tools.graph import harness_credentials as hv
from tools.graph.tests.test_harness_credentials import warm_vault  # noqa: F401 -- fixture


# ── the dashboard side: open_launch_signins over a real warm vault ──

def test_a_claude_bundle_account_opens_as_its_bundle_file(accounts):  # noqa: F811
    payloads, accts, selection = sl.open_launch_signins("claude", "org-A")
    assert set(payloads) == {sl.CLAUDE_BUNDLE_FILENAME}
    bundle = json.loads(payloads[sl.CLAUDE_BUNDLE_FILENAME])["claudeAiOauth"]
    assert (bundle["accessToken"], bundle["refreshToken"]) == ("at-A", "rt-A")
    assert accts == {sl.CLAUDE_BUNDLE_FILENAME: "org-A"}
    assert selection["account_id"] == "org-A"


def test_a_claude_setup_token_travels_as_the_carried_env_file(accounts):  # noqa: F811
    payloads, accts, selection = sl.open_launch_signins("claude", "org-B")
    assert payloads == {f"{sl.ENV_FILE_PREFIX}CLAUDE_CODE_OAUTH_TOKEN": b"sk-B"}
    assert selection["account_id"] == "org-B"


@pytest.mark.parametrize("harness, account, filename, expect", [
    ("codex", "cx-1", sl.CODEX_AUTH_FILENAME, b"at-c"),
    ("grok", "gk-1", sl.GROK_AUTH_FILENAME, b'{"t": 1}')])
def test_codex_and_grok_open_their_one_account(accounts, harness, account,  # noqa: F811
                                               filename, expect):
    payloads, accts, selection = sl.open_launch_signins(harness, None)
    assert set(payloads) == {filename} and expect in payloads[filename]
    assert accts == {filename: account}
    assert selection["account_id"] == account


def test_an_unknown_account_is_refused_by_name(accounts):  # noqa: F811
    assert "nope" in sl.open_launch_signins("codex", "nope")
    assert isinstance(sl.open_launch_signins("claude", "nope"), str)


# ── the launcher side: no vault read, the argv waits for what was delivered ──

def _dashboard_mode(monkeypatch, reply=None, error=None):
    asked = []

    def request(container, harness, account_id=None):
        asked.append((container, harness, account_id))
        if error is not None:
            raise RuntimeError(error)
        return reply

    def forbidden(*a, **k):
        raise AssertionError("the launcher opened the vault itself")

    monkeypatch.setattr(hv, "signins_via_dashboard", lambda: True)
    monkeypatch.setattr(hv, "request_signins", request)
    for name in ("list_public", "read_credential", "list_accounts", "read_account"):
        monkeypatch.setattr(hv, name, forbidden)
    return asked


def test_a_dispatched_launch_waits_for_the_signins_the_dashboard_delivers(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries):
    asked = _dashboard_mode(monkeypatch, {
        "account_id": "org-A", "signins": [sl.CLAUDE_BUNDLE_FILENAME],
        "selection": {"harness": "claude", "account_id": "org-A", "method": "only",
                      "candidates_count": 1, "excluded_count": 0}})
    run = tmp_path / "run"
    assert _run(name="auto-d1", output_dir=str(run), harness="claude") == "fake-container-id"
    assert asked == [("auto-d1", "claude", None)]
    script = " ".join(captured_run[0])
    assert f"{sl.CLAUDE_BUNDLE_FILENAME}:{sl.CLAUDE_BUNDLE_CONTAINER_PATH}" in script
    assert "CLAUDE_CODE_OAUTH_TOKEN=" not in script
    assert signin_deliveries == {"now": [], "background": []}
    meta = json.loads((run / "sessions" / ".session_meta.json").read_text())
    assert meta["harness_token"] == meta["account_selection"]["account_id"] == "org-A"


def test_a_refusal_from_the_dashboard_refuses_the_launch(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries, capsys):
    _dashboard_mode(monkeypatch, error="no launchable Claude account in this machine's vault")
    assert _run(name="auto-d2", output_dir=str(tmp_path / "run"), harness="claude") is None
    assert captured_run == []
    assert "no launchable Claude account" in capsys.readouterr().err
