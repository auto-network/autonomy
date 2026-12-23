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

It moves nothing and tells nobody. The two notes, over real landings, are how
the operator can see whether the program may be switched on.
"""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from tools.landing import record

logger = logging.getLogger(__name__)

EVERY_S = 60
#: How far back on master a landed change is looked for. A night's landings
#: were about 210 commits.
LOOK_BACK = 600
_keys: dict[str, str] = {}
_REVERTS = re.compile(r"^This reverts commit ([0-9a-f]{40})", re.MULTILINE)


def _master(repo: Path) -> list[dict]:
    """``[{sha, key, at}]``: the last commits of *repo*'s checkout, newest
    first, each with when it was committed there, without those that a later
    commit reverts. A key is computed once for each commit."""
    from tools.disclosure.scan_key import scan_key

    out = subprocess.run(["git", "-C", str(repo), "log", f"--max-count={LOOK_BACK}", "--format=%H%x00%ct%x00%B%x01",
                          "HEAD"], capture_output=True, check=True).stdout.decode("utf-8", "replace")
    rows = [entry.lstrip("\n").split("\0", 2) for entry in out.split("\x01") if entry.strip()]
    for gone in set(_keys) - {sha for sha, _at, _message in rows}:
        del _keys[gone]
    found, reverted = [], set()
    for sha, at, message in rows:
        if sha in reverted:
            continue                            # and what it had reverted itself stands again
        reverted.update(_REVERTS.findall(message))
        if sha not in _keys:
            _keys[sha] = scan_key(repo, sha)
        found.append({"sha": sha, "key": _keys[sha], "at": datetime.fromtimestamp(
            int(at), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    return found


def look(org: str, repo: Path, reviewers: list[str]) -> list[str]:
    """One look at every waiting request. Returns the ids it wrote."""
    from tools.disclosure import verdicts

    waiting = {key: item for key, item in record.read_all(org).items() if item["state"] == "waiting"}
    if not waiting:
        return []
    clear = verdicts.read([c["key"] for item in waiting.values() for c in item["commits"]], org)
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
