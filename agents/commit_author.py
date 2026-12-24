"""Who a session's commits are by when nobody has said it for the organization.

``autonomy.commit.identity`` comes first (agents/workspace_manager.py). Without
a row a new person's first commit failed, and an assistant then makes a name up.
The name is known: their own, from their profile. The address goes out with
every commit that is pushed and stays there, so none is taken from anywhere
else: on GitHub it is the one GitHub itself offers for this, which gives no
mailbox away, and otherwise one that is none and says so. Nothing with that one
is pushed (tools/dashboard/push_signed.py).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import unicodedata
import urllib.request

logger = logging.getLogger(__name__)

NO_ADDRESS = "@localhost.invalid"
#: What a repository made here was given before; it names nobody.
STAND_IN = "workspace@local"
_ASKS_S = 5.0
#: How long a token that got no answer isn't asked about again: every start of
#: a session waits for the answer, for each repository.
_NO_ANSWER_S = 300.0
_known: dict[str, str] = {}
_asked_in_vain: dict[str, float] = {}


def is_none(email: str) -> bool:
    return email.lower().endswith(NO_ADDRESS)


def of(org: str | None, url: str) -> tuple[str, str] | None:
    """``(name, email)`` for a commit in the repository at *url*, or None while
    nobody is set up here. Never raises: a session starts without one too."""
    try:
        from tools.dashboard import personal_profile
        name = _plain((personal_profile.get_effective_profile() or {}).get("display_name"))
    except Exception:  # noqa: BLE001
        logger.exception("whose commits they are could not be read")
        return None
    if not name:
        return None
    return name, _githubs_own(org, url) or _made(name)


def _plain(name: object) -> str:
    """The name on one line, without what git itself takes out."""
    text = "".join(" " if unicodedata.category(c).startswith("C") else c for c in str(name or ""))
    return " ".join(re.sub(r"[<>]", " ", text).split())[:120]


def _made(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return (re.sub(r"[^a-z0-9]+", ".", plain).strip(".")[:60].strip(".") or "somebody") + NO_ADDRESS


def _githubs_own(org: str | None, url: str) -> str | None:
    """``ID+LOGIN@users.noreply.github.com`` of the account whose token reaches
    this repository; None for another host, without a token or an answer."""
    from agents import workspace_manager as wm
    try:
        if wm._is_local_url(url):
            return None
        host, path = wm.parse_repo_url(url)
        if host.lower() != "github.com":
            return None
        from agents.capabilities.github.service import github_token_for_owner
        token = github_token_for_owner(path.split("/", 1)[0], org=org)
        key = hashlib.sha256(token.encode()).hexdigest()
        if key not in _known:
            if time.monotonic() - _asked_in_vain.get(key, -_NO_ANSWER_S) < _NO_ANSWER_S:
                return None
            try:
                _known[key] = _ask(token)
            except Exception:
                _asked_in_vain[key] = time.monotonic()
                raise
        return _known[key]
    except Exception as exc:  # noqa: BLE001 -- said, and the made-up address says it is none
        logger.info("commit author: GitHub's address for %s isn't known (%s)", org, type(exc).__name__)
        return None


def _ask(token: str) -> str:
    from tools.dashboard.vault_definition_kinds import GITHUB_USER_URL
    request = urllib.request.Request(GITHUB_USER_URL, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "autonomy-dashboard"})
    with urllib.request.urlopen(request, timeout=_ASKS_S) as answer:
        who = json.loads(answer.read(1 << 20))
    number, login = who["id"], who["login"]
    if type(number) is not int or not re.fullmatch(r"[A-Za-z0-9-]{1,39}(\[bot\])?", login):
        raise ValueError("no account")
    return f"{number}+{login}@users.noreply.github.com"
