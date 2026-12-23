"""Watch mode: what the program would do, while an agent still lands code.

On the machine that keeps the records, once a minute, for each request that
waits:

- it keeps the first moment nothing stopped the request: the program would
  have landed it then. If somebody stops it later, that is a landing which
  should not have happened, and the number to look at first;
- it notices when all its commits have come onto master since it was made, and
  closes the record with what still stopped it at that moment. An empty list
  means the program would have done the same.

By the program's own rules: it does not see whether a change still applies to
the master of the day, or whether the tests pass on the joined result.

What came onto master, and when, is taken from where the checkout was, never
from a commit's own time: a fast-forward keeps that, so the change can be older
than its request.

It moves nothing and tells nobody. The two notes, over real landings, are how
the operator can see whether the program may be switched on.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from tools.git_reverts import undone_by
from tools.landing import record

logger = logging.getLogger(__name__)

EVERY_S = 60
#: How far back on master a landed change is looked for. A night's landings
#: were about 210 commits.
LOOK_BACK = 600
_keys: dict[str, str] = {}
#: The requests that could not be looked at last time.
_failed: set[str] = set()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout.decode("utf-8", "replace")


def _standing(repo: Path) -> list[dict]:
    """``[{sha, key}]``: the last commits of *repo*'s checkout, oldest first,
    without those that a later commit takes out. A key is computed once for
    each commit."""
    from tools.disclosure.scan_key import scan_key

    out = _git(repo, "log", "--topo-order", "--reverse", f"--max-count={LOOK_BACK}", "--format=%H%x00%s%x00%b%x01", "HEAD")
    undoes: dict[str, list[str]] = {}           # commit -> the commits it takes out
    newest: dict[str, str] = {}
    gone: set[str] = set()
    for entry in out.split("\x01")[:-1]:
        sha, title, body = entry.lstrip("\n").split("\0", 2)
        undoes[sha] = undone_by(title, body, undoes, newest)
        for undone in undoes[sha]:
            gone.add(undone)
            gone.difference_update(undoes[undone])      # it undoes a revert: what that took out stands again
        newest.pop(title, None)                 # so that the newest is last
        newest[title] = sha
    for old in set(_keys) - set(undoes):
        del _keys[old]
    for sha in undoes:
        if sha not in _keys:
            _keys[sha] = scan_key(repo, sha)
    return [{"sha": sha, "key": _keys[sha]} for sha in undoes if sha not in gone]


def _moves(repo: Path) -> list[tuple[str, str]]:
    """``[(when, commit)]``: where *repo*'s checkout went, oldest first."""
    out = []
    for line in _git(repo, "log", "-g", "--date=unix", "--format=%H %gd", "HEAD").splitlines():
        sha, _, at = line.partition(" HEAD@{")
        out.append((datetime.fromtimestamp(int(at.rstrip("}")), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), sha))
    return out[::-1]


def _look_at(org: str, repo: Path, request_id: str, item: dict, standing: list[dict], moves: list, clear: dict,
             reviewers: list[str]) -> bool:
    # One from before requests kept it: where the checkout was then.
    base = item.get("base") or next((sha for at, sha in reversed(moves) if at <= item["requested_at"]), "")
    came = set(_git(repo, "rev-list", f"{base}..HEAD").split()) if base else set()

    def arrived(shas: list[str]) -> str:
        """When the checkout first had them all; this look, if git no longer says."""
        return next((at for at, head in moves if at >= item["requested_at"]
                     and not _git(repo, "rev-list", "--max-count=1", *shas, f"^{head}")), record._now())

    return record.observe(org, request_id, [c for c in standing if c["sha"] in came], arrived, clear, reviewers)


def look(org: str, repo: Path, reviewers: list[str]) -> list[str]:
    """One look at every waiting request, and at each that ended without
    having been seen ready. Returns the ids it wrote."""
    from tools.disclosure import verdicts

    items = {key: item for key, item in record.read_all(org).items() if item["state"] == "waiting"
             or item["state"] != "landed" and not item["would_land_at"]}
    if not items:
        return []
    clear = verdicts.read([c["key"] for item in items.values() for c in item["commits"]], org)
    standing, moves, changed = _standing(repo), _moves(repo), []
    for request_id, item in items.items():
        try:
            if _look_at(org, repo, request_id, item, standing, moves, clear, reviewers):
                changed.append(request_id)
            _failed.discard(request_id)
        except Exception:  # noqa: BLE001 -- one that git can't answer for doesn't hide the others
            if request_id not in _failed:       # said once, not every minute
                _failed.add(request_id)
                logger.exception("landing watch: %s cannot be looked at", request_id)
    return changed


def once() -> list[str]:
    """:func:`look`, on the machine that keeps the records; elsewhere nothing."""
    from agents.workspace_manager import REPO_ROOT
    from tools.landing import routes

    home = routes._home()
    if not home or home["machine_pub"] != routes._local()[0]:
        return []
    return look(routes.ORG, REPO_ROOT, home.get("reviewers") or [])


async def run() -> None:
    while True:
        try:
            for request_id in await asyncio.to_thread(once):
                logger.info("landing watch: %s changed", request_id)
        except Exception:  # noqa: BLE001 -- one bad look is not the end of looking
            logger.exception("landing watch: a look failed")
        await asyncio.sleep(EVERY_S)
