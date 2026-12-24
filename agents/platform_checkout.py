"""The platform's own checkout: its git settings and hooks, set anew once.

Git takes programs to run from a repository's config, hooks and attributes.
The first start of this version keeps of the platform's own what an
installation needs and lays the rest aside in the same folder, where the
operator can look at it. Nothing else is touched: no branch, no worktree and
no entry of one, nothing is pruned.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

#: Where an installation has its code (the ``autonomy-code`` volume).
INSTALLED_AT = Path("/app")
MARKER = "platform-git-set-anew"

_KEPT = re.compile(
    r"core\.(bare|filemode|logallrefupdates|repositoryformatversion|ignorecase|symlinks)|gc\.auto|user\.(name|email|signingkey)"
    r"|commit\.gpgsign|beads\.role|autonomy\.worktree\.repo|extensions\.objectformat"
    r"|remote\.[A-Za-z0-9._/-]+\.(url|fetch)|branch\.[A-Za-z0-9._/-]+\.(remote|merge|rebase)")
#: An address, never the name of a program that would fetch it.
_ADDRESS = re.compile(r"(https://|ssh://|[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9_][A-Za-z0-9._-]*:|/)[^\s]*")


def _kept(key: str, value: str) -> bool:
    if _KEPT.fullmatch(key) is None or "\n" in value:
        return False
    return not key.endswith(".url") or (_ADDRESS.fullmatch(value) is not None and "::" not in value)


def _config(*args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "config", *args], capture_output=True, text=True, timeout=15, check=True, cwd="/", env=env).stdout


def set_anew(git_dir: Path) -> Path | None:
    """Do it to *git_dir*; the folder with what was laid aside, None when that is nothing."""
    config, fresh = git_dir / "config", git_dir / "config.anew"
    entries = [e.partition("\n")[::2] for e in _config("--file", str(config), "--no-includes", "--null", "--list").split("\0") if e]
    kept = [(key, value) for key, value in entries if _kept(key, value)]
    changed = len(kept) != len(entries)
    away = []
    hooks = git_dir / "hooks"
    if hooks.is_symlink():
        away.append(hooks)
    elif hooks.is_dir():
        away += [hook for hook in sorted(hooks.iterdir()) if not hook.name.endswith(".sample")]
    away += [p for p in (git_dir / "config.worktree", git_dir / "info" / "attributes") if os.path.lexists(p)]
    if not away and not changed:
        return None
    aside = git_dir / f"before-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
    aside.mkdir(mode=0o700)
    for path in away:
        os.replace(path, aside / "-".join(path.relative_to(git_dir).parts))
    if changed:  # there is a config at every moment: a start may end anywhere here
        shutil.copy2(config, aside / "config")
        fresh.unlink(missing_ok=True)
        fresh.touch(mode=0o644, exist_ok=False)
        for key, value in kept:
            _config("--file", str(fresh), "--add", key, value)
        os.replace(fresh, config)
    return aside


def set_anew_once() -> None:
    """At the first start of an installation that has this version."""
    from tools.data_paths import DATA_ROOT

    root, marker = Path(__file__).resolve().parent.parent, DATA_ROOT / MARKER
    if root != INSTALLED_AT or marker.exists() or not (root / ".git").is_dir():
        return
    aside = set_anew(root / ".git")
    marker.write_text(f"{aside or 'nothing to lay aside'}\n")
    if aside is not None:
        logger.warning("the platform's own git settings are set anew; what was there lies in %s", aside)
