"""Which git hosts are GitHub -- the one rule, shared by the launcher
(``agents.workspace_manager``, which picks a repository's token by it) and the
schema layer's readiness check (``tools.graph.schemas.workspace``), which
cannot import ``agents``. Dependency-free on purpose."""

from __future__ import annotations


def github_host(host: str) -> bool:
    """Whether ``host`` is GitHub: ``github.com``, or an ssh-config alias of it
    such as ``github-autonomy``, which reaches GitHub over https with a token
    like github.com itself."""
    host = host.lower()
    return host == "github.com" or host.startswith("github-")
