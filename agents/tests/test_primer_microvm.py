"""A VM session's primer and commands say which container features it does
not have yet (auto-2uxol.8): directory mounts (its shared folders are
described, E5), the worktree commands, the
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
MOUNT = {"path": "/opt/widgets-data", "kind": "dir", "writable": True, "description": "fixtures",
         "shared_folder": ""}
SHARED = {"path": "/opt/shared/widgets-storage", "kind": "dir", "writable": False,
          "description": "team storage", "shared_folder": "widgets-storage"}


def _mermaid_cap() -> MaterializedCapability:
    return MaterializedCapability(
        contract="diagram", contract_version=1, implementation="autonomy/mermaid",
        implementation_version=1, delivery_mode="mounted_tools",
        package_root="agents/capabilities/mermaid",
        mount_target=f"{CAPABILITIES_MOUNT_DIR}/autonomy-mermaid",
        primer_path="agents/capabilities/mermaid/primer.md")


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setattr(primer_renderer, "_org_mount_rows",
                        lambda config: [dict(MOUNT), dict(SHARED)])
    return _cfg(repos=(RepoMount(host="github.com", repo="auto-network/autonomy",
                                 mount="/workspace/repo", writable=True),),
                capabilities=(_github_cap(), _jira_cap(), _mermaid_cap()))


def test_a_microvm_primer_lists_what_is_not_available_instead_of_describing_it(config):
    out = render_workspace_primer(config, microvm=True)
    assert "## Not available in a VM session yet" in out
    section = out.split("## Not available in a VM session yet", 1)[1].split("\n## ", 1)[0]
    for line in ("Organization directory mounts (`/opt/widgets-data`)",
                 "autonomy/mermaid — its host-installed runtime is not in a VM session"):
        assert line in section, line
    assert "milestone 4" not in section
    # A VM launch mounts the shared folders (E5): described as in a container;
    # the directory mount is not.
    mounts = out.split("## Organizational Mounts", 1)[1].split("\n## ", 1)[0]
    assert "`/opt/shared/widgets-storage`" in mounts and "/opt/widgets-data" not in mounts
    # bd works in a VM session as in a container (auto-2l9hx): described, not listed.
    assert "### bd — Beads Issue Tracker" in out and "`bd`" not in section
    # auto-smc8m: graph worktree serves a VM session through its host.
    assert "graph worktree" not in section
    assert "graph worktree sync [PATH]" in out
    # auto-elc3o: gh and push-signed serve a VM session; its block is described.
    assert "### autonomy/github — source_control@1" in out
    assert "GitHub tools" not in section
    # auto-8yrrt: fetch-origin and a plain git fetch behave as in a container.
    assert "fetch-origin" not in section and "git fetch" not in section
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


def test_gh_runs_in_a_vm_session():
    """auto-elc3o: the gh shim's exit-69 gate is gone."""
    r = _run(["bash", str(REPO / "agents/capabilities/github/bin/gh"), "--version"], microvm=True)
    assert r.returncode != 69 and "not available in a VM session" not in r.stderr + r.stdout


@pytest.mark.parametrize("script", ["push-signed", "gh-broker"])
def test_in_a_vm_session_the_github_clients_name_the_repository_from_its_config(
        script, tmp_path, monkeypatch):
    """auto-elc3o: a VM session's clone has its launch bundle as origin; the
    clients name the repository from autonomy.worktree.repo (auto-5xjcf)."""
    import importlib.machinery
    import importlib.util

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin",
                    "/run/autonomy/bundle/repos/autonomy.bundle"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "autonomy.worktree.repo", "autonomy"],
                   check=True)
    monkeypatch.chdir(tmp_path)
    loader = importlib.machinery.SourceFileLoader(
        f"client_{script.replace('-', '_')}", str(REPO / "agents/capabilities/github/bin" / script))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    name = (lambda: module.repo_name()) if script == "push-signed" else (lambda: module.repo_name([]))
    monkeypatch.delenv("AUTONOMY_SESSION_BACKEND", raising=False)
    if script == "push-signed":
        # The shared resolver (worktree_repo, auto-fz19l): the config names the
        # repository wherever it is set; a container without it reads origin.
        assert name() == "autonomy"
        subprocess.run(["git", "-C", str(tmp_path), "config", "--unset", "autonomy.worktree.repo"],
                       check=True)
        assert name() == "autonomy.bundle"
        subprocess.run(["git", "-C", str(tmp_path), "config", "autonomy.worktree.repo", "autonomy"],
                       check=True)
    else:
        assert name() == "autonomy.bundle"           # a container reads origin's name
    monkeypatch.setenv("AUTONOMY_SESSION_BACKEND", "microvm")
    assert name() == "autonomy"
    # Without it a VM session's clone names no repository: refused, never the
    # bundle's name (auto-elc3o Pass B b615).
    subprocess.run(["git", "-C", str(tmp_path), "config", "--unset", "autonomy.worktree.repo"],
                   check=True)
    if script == "push-signed":
        with pytest.raises(subprocess.CalledProcessError):
            name()
    else:
        assert name() == ""
