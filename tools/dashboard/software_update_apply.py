"""Run an applied update's actions and record each phase (auto-ytkfd).

Started by ``software_update.start_apply`` in a container of its own, on the
dashboard's image, with the Docker socket, the code volume at ``/app`` and the
data volume (graph://2018893a-478 §3.3 steps 2-3). Every Compose command runs
from ``/app``, the node's only Compose project directory, with its ``.env``
and ``docker-compose.override.yml``; the recreate is ``deploy/recreate.sh``,
as ``software_update.RECREATE_COMMAND`` runs it.

    python3 -m tools.dashboard.software_update_apply FROM TO ACTION...
"""

from __future__ import annotations

import subprocess
import sys

from tools.dashboard import software_update as su

COMMANDS: dict[str, list[str]] = {
    su.REBUILD_NODE_IMAGE: ["docker", "compose", "build", "dashboard"],
    su.RECREATE: ["sh", "deploy/recreate.sh"],
    su.RESTART_DISPATCHER: ["docker", "compose", "restart", "dispatcher"],
    su.RESTART_DASHBOARD: ["docker", "compose", "restart", "dashboard"],
}


def run(actions: list[str], span: dict, *, runner=subprocess.run) -> bool:
    """Run *actions* in order from /app, recording each phase; stop at the
    first that fails, recording ``failed`` with its step. True when all ran."""
    for action in actions:
        su.record_phase(action, **span)
        result = runner(COMMANDS[action], cwd=str(su._REPO_ROOT), capture_output=True, text=True)
        if result.returncode != 0:
            su.record_phase("failed", step=action,
                            error=(result.stderr or result.stdout).strip()[-2000:], **span)
            return False
    su.record_phase("done", **span)
    return True


def main(argv: list[str]) -> int:
    old, new, *actions = argv
    return 0 if run(actions, {"from": old, "to": new, "actions": actions}) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
