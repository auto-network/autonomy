"""No session secret is ever a `docker run` argument (audit 2026-12-06).

A secret in argv is readable by every user on the host (`ps`,
/proc/<pid>/cmdline) for as long as the process lives. For an interactive
session the whole `docker run` command is handed to tmux, so it lived for the
session's entire life. A secret passed as `-e` is also docker env, readable by
anyone who can `docker inspect`. The session token, the Claude setup token,
the tracker password and every secret workspace or capability value now reach
the container as /run/secrets/env.<NAME> files in its private ramfs, delivered
once it runs and exported by the sign-in prefix. These tests pin that
property on both launch entry points, and pin the two shell steps that
consume the files.
"""

from __future__ import annotations

import os
import subprocess
import sys
import types

import pytest

from agents import launch_session_cli, session_launcher
from agents.tests.test_session_launcher import (  # noqa: F401 - fixtures
    captured_run, fake_crosstalk, neutralize_launch_preflight, platform_snapshot,
    signin_deliveries,
)
from agents.workspace_settings import MaterializedCapability

RAW_TOKEN = "crosstalk-secret-0123456789"
SETUP_TOKEN = "sk-ant-oat01-setup-secret"
WORKSPACE_SECRET = "ghp_workspace_secret"
HOST_SECRET = "host-env-secret"
TRACKER_PASSWORD = "tracker-pw-secret"
SECRETS = {
    "CROSSTALK_TOKEN": RAW_TOKEN,
    "CLAUDE_CODE_OAUTH_TOKEN": SETUP_TOKEN,
    "GH_TOKEN": WORKSPACE_SECRET,
    "DEMO_HOST": HOST_SECRET,
    "BEADS_DOLT_PASSWORD": TRACKER_PASSWORD,
}


@pytest.fixture(autouse=True)
def _the_operator_said_yes(monkeypatch):
    """What a start is asked about is tests/test_machine_reach.py's."""
    from agents import machine_reach
    monkeypatch.setattr(machine_reach, "require", lambda *_, **__: None)


@pytest.fixture
def secret_sources(monkeypatch):
    monkeypatch.setattr(session_launcher.secrets, "token_urlsafe", lambda n=32: RAW_TOKEN)
    monkeypatch.setattr(session_launcher, "_resolve_credentials",
                        lambda **kw: {"type": "token", "token": SETUP_TOKEN})
    monkeypatch.setattr(session_launcher, "_resolve_credential",
                        lambda key, **_: WORKSPACE_SECRET)
    monkeypatch.setattr(session_launcher, "_beads_credential_secret_env",
                        lambda org: {"BEADS_DOLT_PASSWORD": TRACKER_PASSWORD})
    monkeypatch.setenv("DEMO_SRC", HOST_SECRET)


def _launch(tmp_path, **kw):
    cap = MaterializedCapability(
        contract="source_control", contract_version=1,
        implementation="autonomy/github", implementation_version=1,
        delivery_mode="image_baked", package_root="agents/capabilities/github",
        mount_target="/opt/autonomy/capabilities/autonomy-github",
        env_bindings={"DEMO_HOST": "host:DEMO_SRC"},
    )
    return session_launcher.launch_session(
        session_type="container", name="auto-sec", prompt=None,
        image="session-widgets", metadata={"org": "test-org"},
        output_dir=str(tmp_path / "run"), capabilities=(cap,),
        extra_env={"GH_TOKEN": "credential:github.token", "PLAIN": "literal"},
        **kw,
    )


def _assert_no_secret(text: str) -> None:
    for name, value in SECRETS.items():
        assert value not in text, f"{name}'s value is in the docker command"


def test_a_detached_launch_puts_no_secret_in_argv_and_delivers_each_as_a_file(
        tmp_path, fake_crosstalk, captured_run, signin_deliveries, secret_sources):
    assert _launch(tmp_path, detach=True) == "fake-container-id"
    cmd = captured_run[0]
    _assert_no_secret("\0".join(cmd))
    assert "PLAIN=literal" in cmd                       # a literal is still -e
    for name, value in SECRETS.items():
        assert signin_deliveries["values"][f"env.{name}"] == value.encode(), name
    # ... and the prefix waits for and exports every one of them.
    script = cmd[cmd.index("autonomy-signin") - 1]
    for name in SECRETS:
        assert f'f="/run/secrets/env.{name}"' in script and f"export {name};" in script


def test_an_interactive_launch_hands_tmux_a_command_with_no_secret(
        tmp_path, fake_crosstalk, captured_run, signin_deliveries, secret_sources):
    """The string returned for tmux lives in argv for the whole session."""
    out = _launch(tmp_path, detach=False)
    assert isinstance(out, str) and out.startswith("docker run")
    _assert_no_secret(out)
    [(name, files)] = signin_deliveries["background"]
    assert name == "auto-sec" and {f"env.{n}" for n in SECRETS} <= set(files)


def test_the_foreground_cli_puts_no_setup_token_in_argv(tmp_path, monkeypatch):
    monkeypatch.setattr(session_launcher, "_ensure_platform_snapshot", lambda: None)
    monkeypatch.setattr(launch_session_cli, "_workspace_model", lambda wid: None)
    monkeypatch.setattr(launch_session_cli, "_workspace_runtime",
                        lambda wid: (False, "standard"))
    monkeypatch.setattr(session_launcher, "_resolve_credentials",
                        lambda **kw: {"type": "token", "token": SETUP_TOKEN})
    monkeypatch.setattr(session_launcher, "_signin_payloads", lambda acct, **_k: {})
    delivered = {}
    monkeypatch.setattr(session_launcher, "deliver_signins_in_background",
                        lambda name, payloads, accounts=None: delivered.update(payloads))
    monkeypatch.setattr(sys, "argv", [
        "launch_session_cli", "--harness", "claude", "--name", "t",
        "--org", "o", "--image", "x", "--output-dir", str(tmp_path / "run"),
    ])
    captured = {}
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **k: captured.update(cmd=cmd)
                        or types.SimpleNamespace(returncode=0))
    assert launch_session_cli.main() == 0
    assert SETUP_TOKEN not in "\0".join(captured["cmd"])
    assert delivered["env.CLAUDE_CODE_OAUTH_TOKEN"] == SETUP_TOKEN.encode()


def test_the_auth_helpers_never_return_a_token_as_an_arg(tmp_path):
    creds = {"type": "token", "token": SETUP_TOKEN}
    assert session_launcher._setup_auth_docker_args(creds, tmp_path) == []
    assert session_launcher._auth_secret_env(creds) == {
        "CLAUDE_CODE_OAUTH_TOKEN": SETUP_TOKEN}
    assert session_launcher._auth_secret_env({"type": "vault"}) == {}
    assert session_launcher._setup_auth_docker_args({"type": "bogus"}, tmp_path) is None


def _run_with_secrets_dir(argv: list[str], secrets_dir, script_index: int, tail: list[str]):
    argv = list(argv)
    argv[script_index] = argv[script_index].replace("/run/secrets", str(secrets_dir))
    return subprocess.run([*argv, *tail], capture_output=True, text=True, timeout=30)


def test_the_prefix_exports_the_delivered_value(tmp_path, monkeypatch):
    (tmp_path / "env.CROSSTALK_TOKEN").write_text(RAW_TOKEN)
    monkeypatch.setattr(session_launcher, "SIGNIN_WAIT_S", 0.3)
    argv = session_launcher.signin_argv_prefix(["env.CROSSTALK_TOKEN"])
    assert RAW_TOKEN not in "\0".join(argv)
    r = _run_with_secrets_dir(argv, tmp_path, 2, ["sh", "-c", 'printf %s "$CROSSTALK_TOKEN"'])
    assert r.returncode == 0 and r.stdout == RAW_TOKEN


def test_session_exec_loads_the_session_secrets_without_argv(tmp_path):
    """`docker exec` inherits docker env only; the gh shim must still talk to
    the dashboard as the session."""
    (tmp_path / "env.CROSSTALK_TOKEN").write_text(RAW_TOKEN)
    (tmp_path / "env.9BAD").write_text("x")             # not a shell name: skipped
    (tmp_path / "claude-bundle.json").write_text("{}")  # not env: skipped
    argv = session_launcher.session_exec_argv("auto-sec", ["gh", "auth", "status"])
    assert argv[:3] == ["docker", "exec", "auto-sec"]
    assert argv[-3:] == ["gh", "auth", "status"]
    assert RAW_TOKEN not in "\0".join(argv)
    local = argv[3:argv.index("autonomy-exec") + 1]     # the in-container part
    r = _run_with_secrets_dir(local, tmp_path, 2,
                              ["sh", "-c", 'printf %s "$CROSSTALK_TOKEN"; env | grep -c 9BAD || true'])
    assert r.returncode == 0 and r.stdout == RAW_TOKEN + "0\n"
