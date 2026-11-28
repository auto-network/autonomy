"""The worktree's repository name, as the session's dashboard names it.

The one resolver shared by push-signed, fetch-origin (copied beside them into
cap-bin, agents.session_launcher.GITHUB_SESSION_TOOLS) and ``graph software
publish``.
"""
import os
import subprocess


def repo_name() -> str:
    # The clone's own name for its repository, written by the session's commit
    # setup in a container worktree and a VM clone alike (auto-5xjcf).
    name = subprocess.run(["git", "config", "--get", "autonomy.worktree.repo"],
                          capture_output=True, text=True).stdout.strip()
    if name:
        return name
    if os.environ.get("AUTONOMY_SESSION_BACKEND") == "microvm":
        # A VM clone's origin is its launch bundle: without the config nothing
        # names its repository, so refuse, never the bundle's name (auto-elc3o
        # Pass B b615).
        raise subprocess.CalledProcessError(1, "git config --get autonomy.worktree.repo")
    url = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True,
                         text=True, check=True).stdout.strip().rstrip("/")
    name = url.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return name[:-4] if name.endswith(".git") else name
