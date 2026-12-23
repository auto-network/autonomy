"""Watch mode: what the program would do, while an agent still lands code.

On the machine that keeps the records, once a minute, for each request that
waits:

- it notes when nothing stopped the request any more: from then on the
  program would have landed it;
- it notices when all its commits are on master, by whatever way they got
  there, closes the record with the commits they became, and keeps what still
  stopped it then. An empty list means the program would have done the same.

It moves nothing and tells nobody. The two notes, over real landings, are how
the operator can see whether the program may be switched on.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path

from tools.landing import record

logger = logging.getLogger(__name__)

EVERY_S = 60
#: How far back on master a landed change is looked for. A night's landings
#: were about 210 commits.
LOOK_BACK = 600
_keys: dict[str, str] = {}


def _master(repo: Path) -> dict[str, str]:
    """``{scan key: commit}`` of the last commits of *repo*'s checkout. A key
    is computed once for each commit; the newest commit wins."""
    from tools.disclosure.scan_key import scan_key

    shas = subprocess.run(["git", "-C", str(repo), "rev-list", f"--max-count={LOOK_BACK}", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.split()
    for gone in set(_keys) - set(shas):
        del _keys[gone]
    found: dict[str, str] = {}
    for sha in shas:
        if sha not in _keys:
            _keys[sha] = scan_key(repo, sha)
        found.setdefault(_keys[sha], sha)
    return found


def look(org: str, repo: Path, reviewers: list[str]) -> list[str]:
    """One look at every waiting request. Returns the ids it wrote."""
    from tools.disclosure import verdicts

    waiting = {key: item for key, item in record.read_all(org).items() if item["state"] == "waiting"}
    if not waiting:
        return []
    clear = verdicts.read([c["key"] for item in waiting.values() for c in item["commits"]][:500], org)
    master, changed = _master(repo), []
    for request_id in waiting:
        try:
            if record.observe(org, request_id, master, clear, reviewers):
                changed.append(request_id)
        except record.Refused:
            pass                                # it was withdrawn meanwhile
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
