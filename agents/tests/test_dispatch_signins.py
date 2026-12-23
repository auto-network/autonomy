"""auto-u0q28 step 1: a launcher that cannot open the vault (the dispatcher's
container) has the dashboard choose, open and deliver its sign-ins; it
learns only the account id and the filenames its argv waits for."""

from __future__ import annotations

import json

import pytest

from agents import session_launcher as sl
from agents.tests.test_choose_reads_no_vault import _forbid_vault, accounts  # noqa: F401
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


# ── the dashboard side over a real warm vault ──

def test_the_choice_reads_public_rows_only(accounts, monkeypatch):  # noqa: F811
    _forbid_vault(monkeypatch)
    assert sl.choose_launch_signins("claude", "org-A")[:2] == (
        "org-A", [sl.CLAUDE_BUNDLE_FILENAME])
    assert sl.choose_launch_signins("claude", "org-B")[:2] == (
        "org-B", [f"{sl.ENV_FILE_PREFIX}CLAUDE_CODE_OAUTH_TOKEN"])
    assert sl.choose_launch_signins("codex")[:2] == ("cx-1", [sl.CODEX_AUTH_FILENAME])
    assert sl.choose_launch_signins("grok")[:2] == ("gk-1", [sl.GROK_AUTH_FILENAME])
    assert isinstance(sl.choose_launch_signins("codex", "nope"), str)


def test_a_claude_bundle_account_opens_as_its_bundle_file(accounts):  # noqa: F811
    payloads = sl.open_launch_signins("claude", "org-A")
    assert set(payloads) == {sl.CLAUDE_BUNDLE_FILENAME}
    bundle = json.loads(payloads[sl.CLAUDE_BUNDLE_FILENAME])["claudeAiOauth"]
    assert (bundle["accessToken"], bundle["refreshToken"]) == ("at-A", "rt-A")


def test_a_claude_setup_token_travels_as_the_carried_env_file(accounts):  # noqa: F811
    assert sl.open_launch_signins("claude", "org-B") == {
        f"{sl.ENV_FILE_PREFIX}CLAUDE_CODE_OAUTH_TOKEN": b"sk-B"}


@pytest.mark.parametrize("harness, account, filename, expect", [
    ("codex", "cx-1", sl.CODEX_AUTH_FILENAME, b"at-c"),
    ("grok", "gk-1", sl.GROK_AUTH_FILENAME, b'{"t": 1}')])
def test_codex_and_grok_open_their_one_account(accounts, harness, account,  # noqa: F811
                                               filename, expect):
    payloads = sl.open_launch_signins(harness, account)
    assert set(payloads) == {filename} and expect in payloads[filename]


def test_an_account_that_does_not_open_is_refused(accounts):  # noqa: F811
    assert isinstance(sl.open_launch_signins("codex", "nope"), str)
    assert isinstance(sl.open_launch_signins("claude", "nope"), str)


# ── the launcher side: choose before docker run, deliver after it ──

CHOICE = {"account_id": "org-A", "signins": [sl.CLAUDE_BUNDLE_FILENAME],
          "selection": {"harness": "claude", "account_id": "org-A", "method": "only",
                        "candidates_count": 1, "excluded_count": 0}}


def _dashboard_mode(monkeypatch, choice=CHOICE, error=None, refuse=None):
    calls = []

    def request_choice(harness, account_id=None):
        calls.append(("choose", harness, account_id))
        if error is not None:
            raise RuntimeError(error)
        return choice

    def request_delivery(container_id, harness, account_id, run=None):
        if refuse:
            raise RuntimeError(refuse)
        calls.append(("deliver", container_id, harness, account_id, *(run or {}).values()))
        return {"delivered": choice["signins"]}

    def forbidden(*a, **k):
        raise AssertionError("the launcher opened the vault itself")

    monkeypatch.setattr(hv, "signins_via_dashboard", lambda: True)
    monkeypatch.setattr(hv, "request_signin_choice", request_choice)
    monkeypatch.setattr(hv, "request_signin_delivery", request_delivery)
    for name in ("list_public", "read_credential", "list_accounts", "read_account"):
        monkeypatch.setattr(hv, name, forbidden)
    return calls


def test_a_dispatched_launch_chooses_first_and_delivers_to_the_container_it_ran(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries):
    calls = _dashboard_mode(monkeypatch)
    run = tmp_path / "run"
    assert _run(name="auto-d1", output_dir=str(run), harness="claude") == "fake-container-id"
    assert calls == [("choose", "claude", None),
                     ("deliver", "fake-container-id", "claude", "org-A")]
    script = " ".join(captured_run[0])
    assert f"{sl.CLAUDE_BUNDLE_FILENAME}:{sl.CLAUDE_BUNDLE_CONTAINER_PATH}" in script
    assert "CLAUDE_CODE_OAUTH_TOKEN=" not in script
    # The launcher delivers nothing from the vault itself: only the session
    # token it minted here, as a file (never an argv value).
    assert signin_deliveries["now"] == [("auto-d1", ["env.CROSSTALK_TOKEN"])]
    assert signin_deliveries["background"] == []
    token = signin_deliveries["values"]["env.CROSSTALK_TOKEN"].decode()
    assert token not in script
    meta = json.loads((run / "sessions" / ".session_meta.json").read_text())
    assert meta["harness_token"] == meta["account_selection"]["account_id"] == "org-A"


def test_a_refused_launch_requests_no_delivery(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries):
    from agents import launch_preflight

    calls = _dashboard_mode(monkeypatch)
    monkeypatch.setattr(launch_preflight, "preflight", lambda **kw: [
        launch_preflight.LaunchProblem("image", "session-widgets", "not built")])
    assert _run(name="auto-d3", output_dir=str(tmp_path / "run"), harness="claude") is None
    assert captured_run == []
    assert [c[0] for c in calls] == ["choose"]


def test_a_refused_choice_refuses_the_launch(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries, capsys):
    calls = _dashboard_mode(monkeypatch,
                            error="no launchable claude account in this machine's vault")
    assert _run(name="auto-d2", output_dir=str(tmp_path / "run"), harness="claude") is None
    assert captured_run == [] and [c[0] for c in calls] == ["choose"]
    assert "no launchable claude account" in capsys.readouterr().err


# ── a job's secrets, by the same way (auto-atkxk) ──

def _scan(tmp_path, monkeypatch, **mode):
    from agents.dispatcher import librarian_vault_links

    calls = _dashboard_mode(monkeypatch, **mode)
    monkeypatch.setattr(sl, "_resolve_credential", lambda *a, **k: pytest.fail("the launcher opened the vault itself"))
    monkeypatch.setattr(sl, "_image_entrypoint", lambda _image: ["/entrypoint.sh"])
    return calls, _run(name="lib-1", output_dir=str(tmp_path / "run"), harness="claude", session_type="librarian",
                       metadata={"job_id": "job-1", "job_type": "disclosure_scan", "org": "widgets",
                                 "use": "librarian.disclosure_scan"},
                       vault_links=librarian_vault_links("disclosure_scan", "widgets"))


def test_a_jobs_container_waits_for_its_secret_and_the_dashboard_is_told_only_the_job(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries):
    calls, launched = _scan(tmp_path, monkeypatch)
    assert launched == "fake-container-id"
    assert calls[1] == ("deliver", "fake-container-id", "claude", "org-A", "job-1")
    script = " ".join(captured_run[0])
    assert "vault.disclosure.denylist:/home/agent/disclosure.denylist" in script
    assert "/entrypoint.sh" in captured_run[0]


def test_a_job_without_its_secret_does_not_start(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries, capsys):
    _calls, launched = _scan(tmp_path, monkeypatch, refuse="widgets:disclosure.denylist could not be opened")
    assert launched is None and "vault.disclosure.denylist" in capsys.readouterr().err


def test_a_beads_container_waits_for_its_links_and_its_secret_environment(
        tmp_path, monkeypatch, fake_crosstalk, captured_run, signin_deliveries):
    from agents.workspace_settings import VaultLink

    calls = _dashboard_mode(monkeypatch)
    monkeypatch.setattr(sl, "_resolve_credential", lambda *a, **k: pytest.fail("the launcher opened the vault itself"))
    monkeypatch.setattr(sl, "_image_entrypoint", lambda _image: ["/entrypoint.sh"])
    assert _run(name="agent-wid-1-7", output_dir=str(tmp_path / "run"), harness="claude",
                metadata={"org": "widgets", "use": "bead.build", "bead_id": "wid-1", "workspace_id": "shop"},
                extra_env={"TOKEN": "credential:widgets:token", "MODE": "fast"},
                vault_links=(VaultLink(key="widgets:license", vault="license", path="/home/agent/license"),))
    assert calls[1] == ("deliver", "fake-container-id", "claude", "org-A", "wid-1", "shop")
    script = " ".join(captured_run[0])
    assert "vault.license:/home/agent/license" in script and "env.TOKEN" in script and "MODE=fast" in captured_run[0]
    assert "credential:widgets:token" not in script
