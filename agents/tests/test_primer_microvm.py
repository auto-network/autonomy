"""A VM session's primer and commands say which container features it does
not have yet (auto-2uxol.8): shared folders, the worktree commands, the
GitHub tools, and each capability whose host-installed runtime the launch
bundle does not carry. bd is a VM session's as a container's (auto-2l9hx).
A container session is unchanged."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents import primer_renderer
from agents.primer_renderer import render_workspace_primer
from agents.tests.test_primer_renderer import _cfg, _github_cap, _jira_cap
from agents.workspace_settings import CAPABILITIES_MOUNT_DIR, MaterializedCapability, RepoMount

REPO = Path(__file__).resolve().parents[2]
MOUNT = {"path": "/opt/widgets-data", "kind": "dir", "writable": True, "description": "fixtures"}


def _mermaid_cap() -> MaterializedCapability:
    return MaterializedCapability(
        contract="diagram", contract_version=1, implementation="autonomy/mermaid",
        implementation_version=1, delivery_mode="mounted_tools",
        package_root="agents/capabilities/mermaid",
        mount_target=f"{CAPABILITIES_MOUNT_DIR}/autonomy-mermaid",
        primer_path="agents/capabilities/mermaid/primer.md")


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setattr(primer_renderer, "_org_mount_rows", lambda config: [dict(MOUNT)])
    return _cfg(repos=(RepoMount(host="github.com", repo="auto-network/autonomy",
                                 mount="/workspace/repo", writable=True),),
                capabilities=(_github_cap(), _jira_cap(), _mermaid_cap()))


def test_a_microvm_primer_lists_what_is_not_available_instead_of_describing_it(config):
    out = render_workspace_primer(config, microvm=True)
    assert "## Not available in a VM session yet" in out
    section = out.split("## Not available in a VM session yet", 1)[1].split("\n## ", 1)[0]
    for line in ("Organization shared folders (`/opt/widgets-data`) (milestone 4)",
                 "GitHub tools (autonomy/github: gh, push-signed, fetch-origin) (milestone 3)",
                 "autonomy/mermaid — its host-installed runtime is not in a VM session"):
        assert line in section, line
    # The replaced sections are gone.
    assert "## Organizational Mounts" not in out
    # bd works in a VM session as in a container (auto-2l9hx): described, not listed.
    assert "### bd — Beads Issue Tracker" in out and "`bd`" not in section
    # auto-smc8m: graph worktree serves a VM session through its host.
    assert "graph worktree" not in section
    assert "graph worktree sync [PATH]" in out
    assert "### autonomy/github — source_control@1" not in out
    assert "### autonomy/mermaid — diagram@1" not in out
    # A capability with no host_install still renders.
    assert "### autonomy/jira — issue_tracker@1" in out


def test_a_container_primer_is_unchanged(config):
    out = render_workspace_primer(config)
    assert out == render_workspace_primer(config, microvm=False)
    assert "## Not available in a VM session yet" not in out
    for section in ("## Organizational Mounts", "### bd — Beads Issue Tracker",
                    "graph worktree sync [PATH]", "### autonomy/github — source_control@1",
                    "### autonomy/mermaid — diagram@1"):
        assert section in out, section


def _run(argv, *, microvm: bool):
    env = {k: v for k, v in os.environ.items() if k != "AUTONOMY_SESSION_BACKEND"}
    if microvm:
        env["AUTONOMY_SESSION_BACKEND"] = "microvm"
    return subprocess.run(argv, capture_output=True, text=True, env=env, cwd=REPO, timeout=60)


@pytest.mark.parametrize("argv, message", [
    (["bash", str(REPO / "agents/capabilities/github/bin/gh"), "pr", "list"],
     "gh: not available in a VM session yet (milestone 3)"),
])
def test_each_command_says_so_in_one_line_in_a_vm_session(argv, message):
    r = _run(argv, microvm=True)
    assert r.returncode == 69
    assert r.stderr.strip() == message and r.stdout == ""


def test_without_the_backend_the_commands_run_as_before():
    # Each reaches its own behaviour, not the VM line (exit code is theirs).
    for argv in (["bash", str(REPO / "tools/beads/bd"), "--version"],
                 [sys.executable, "-m", "tools.graph", "worktree", "--help"]):
        r = _run(argv, microvm=False)
        assert "not available in a VM session" not in r.stderr + r.stdout


def test_graph_worktree_runs_in_a_vm_session():
    """auto-smc8m: the exit-69 gate is gone; graph worktree reaches its own
    behaviour in a VM session."""
    r = _run([sys.executable, "-m", "tools.graph", "worktree", "--help"], microvm=True)
    assert r.returncode == 0 and "not available in a VM session" not in r.stderr + r.stdout
